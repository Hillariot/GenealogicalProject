#!/usr/bin/env bash
# Manual only. bash deploy_semantic_v41.sh --apply FULL_COMMIT [trusted-local-checkout]
set -Eeuo pipefail
umask 077
export LC_ALL=C.UTF-8
if [[ ${1:-} != --apply || ! ${2:-} =~ ^[0-9a-f]{40}$ || $# -gt 3 ]]; then
    echo 'Usage: bash deploy_semantic_v41.sh --apply FULL_COMMIT [trusted-local-checkout]' >&2
    exit 64
fi
REV=$2
OLD=ecad6859319335cc2b68c6b504c4341b2e146ee7
PARENT=7e11a9d6963407eff1cf18eecffff4d9654e3c69
INITIAL=a0f1ec2dc0299c422763ffb4456165f0a8d59f82
ROOT=/srv/genealogical
REPO=https://github.com/Hillariot/GenealogicalProject.git
if [[ -n ${3:-} ]]; then
    REPO=$(realpath -e -- "$3")
    git -C "$REPO" cat-file -e "$REV^{commit}"
fi
cd "$ROOT"
test -d deploy
sudo -v
exec 9>>"$ROOT/.gp-semantic41.lock"
flock -n 9 || { echo 'Другой запуск ещё работает.' >&2; exit 1; }
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
SRC="$ROOT/source-${REV:0:7}-$STAMP"
echo "===== 1. Получение проверенного релиза $REV ====="
mkdir -m 700 "$SRC"
(
    umask 022
    git -C "$SRC" init -q
    git -C "$SRC" remote add origin "$REPO"
    git -C "$SRC" fetch --no-tags --depth=4 origin "$REV"
    test "$(git -C "$SRC" rev-parse FETCH_HEAD)" = "$REV"
    test "$(git -C "$SRC" rev-list --parents -n1 FETCH_HEAD)" = "$REV $PARENT"
    test "$(git -C "$SRC" rev-list --parents -n1 "$PARENT")" = "$PARENT $INITIAL"
    test "$(git -C "$SRC" rev-list --parents -n1 "$INITIAL")" = "$INITIAL $OLD"
    git -C "$SRC" diff --quiet "$OLD" "$REV" -- . ':(exclude)examples/genealogy-service/services/extraction/**'
    git -C "$SRC" -c core.autocrlf=false checkout --detach "$REV"
    git -C "$SRC" diff --stat "$OLD" "$REV"
)
sudo python3 -I -u - "$SRC" "$REV" "$OLD" "$STAMP" <<'PYTHON'
import copy
import fcntl
import json
import os
import re
import signal
import subprocess as sp
import sys
import tarfile
import time
from pathlib import Path

os.umask(0o077)
source, revision, previous, stamp = sys.argv[1:]
root = Path('/srv/genealogical')
base = Path(source) / 'examples/genealogy-service'
roles = ('api', 'dispatcher', 'worker')
services = (*roles, 'postgres', 'redis', 'web')
lock = (root / '.semantic-deploy.lock').open('a')
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
old_digest = '62d6effe9f6301208acf7bfd48ab8ca1461cdb342c679de55da3332efa1cfc86'

new_digest = '110f84dc3a7e8657fe2c2df2f5a3ae57ca769259eaf49ecf33fc876c7c6d73c4'

def require(ok, why):
    if not ok:
        raise RuntimeError(why)

def docker(*args, show=False, timeout=100, **kw):
    result = sp.run(['docker', *args], stdout=None if show else sp.PIPE,
                    check=True, timeout=timeout, text=True, **kw)
    return '' if show else result.stdout.strip()

def name(role):
    return 'genealogical-' + role + '-1'

def inspect(role):
    return json.loads(docker('inspect', name(role)))[0]

def env(c):
    return dict(item.split('=', 1) for item in c['Config']['Env'])

def image_id(tag):
    return docker('image', 'inspect', '--format', '{{.Id}}', tag)

def tags(sha):
    image = 'genealogical-runtime:' + sha[:7]
    return {r: image + ('-rapidocr' if r == 'worker' else '') for r in roles}

def running(c):
    st = c['State']
    return st['Status'] == 'running' and st.get('Health', {}).get('Status', 'healthy') == 'healthy'

def readiness():
    docker('exec', name('api'), 'python', '-c', """
import json,urllib.request
with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
        'http://127.0.0.1:8000/health/ready', timeout=8) as resp:
    data = json.load(resp)
    if resp.status != 200 or data.get('status') != 'ok' or any(
        data.get('checks',{}).get(k) != 'ok' for k in ('postgres','redis')
    ):
        raise SystemExit('API readiness failed')
""", timeout=15)
    print('API /health/ready, PostgreSQL, Redis — OK')

def digest(role, expected):
    value = docker('exec', name(role), 'python', '-c',
        'from genealogy_extraction.compatibility import runtime_implementation_digest as digest; print(digest())')
    require(value == expected, f'{role} — установленные модули отличаются от релиза')

def labels(c, key):
    return c['Config']['Labels'].get('com.docker.compose.' + key, '')

def reload_web():
    docker('exec', name('web'), 'nginx', '-t')
    docker('exec', name('web'), 'nginx', '-s', 'reload')

def check_roles(images, ids, expected, fresh):
    for r in roles:
        c = inspect(r)
        require(running(c) and c['Image'] == ids[r] and c['Config']['Image'] == images[r],
                f'{r} — некорректный образ или статус')
        if fresh:
            require(c['RestartCount'] == 0, f'{r} перезапускался')
        effective = env(live[r]).copy()
        if images == new:
            effective['GP_SEMANTIC_41'] = '1'
        require(env(c) == effective, f'{r} — изменились переменные окружения')
        digest(r, expected)
        print(r, images[r], c['State']['Status'], 'restarts=', c['RestartCount'])
    readiness()

print('===== 2. Проверка конфигурации работающего GP =====')
live = {r:inspect(r) for r in services}
for r,c in live.items():
    require(labels(c,'project') == 'genealogical' and labels(c,'service') == r and running(c),
            f'{r} недоступен или принадлежит другому проекту')
    print(r, c['Config']['Image'], c['State']['Status'])
old, new = tags(previous), tags(revision)
current = {r:live[r]['Config']['Image'] for r in roles}
old_ids = {r:live[r]['Image'] for r in roles}
if current == new:
    check_roles(new, {r:image_id(new[r]) for r in roles}, new_digest, False)
    print('GP_ALREADY_DEPLOYED', revision)
    sys.exit(0)
require(current == old, 'Исходная версия отличается от ecad685. Переключение отменено.')
api = live['api']
for r in roles:
    for label in ('project.working_dir','project.config_files','project.environment_file'):
        require(labels(live[r],label) == labels(api,label), 'Разные настройки Compose у ' + r)
    require(image_id(old[r]) == old_ids[r], f'Старый тег {r} указывает на другой образ')
workdir = labels(api, 'project.working_dir')
files = labels(api, 'project.config_files').split(',')
envfiles = labels(api, 'project.environment_file').split(',')
require(envfiles == [str(root/'deploy/.env'), str(root/'deploy/ocr-node-worker.env')],
        'Неожиданный список env-файлов. Проверьте конфигурацию проекта.')
command = ['compose','-p','genealogical','--project-directory',workdir]
for flag,paths in [('--env-file', envfiles), ('-f',files)]:
    for path in paths:
        require(Path(path).is_file() and root in Path(path).resolve().parents,
                'Не найден файл GP или путь вне /srv/genealogical')
        command.extend([flag,path])
print('Compose файлов', len(files), 'файлов окружения', len(envfiles))

def render(cmd):
    return json.loads(docker(*cmd, 'config', '--format','json'))

before = render(command)
for r in roles:
    spec = before['services'][r]
    require(spec['image'] == old[r], f'{r} — текущий Compose не соответствует контейнеру')
    require(all(env(live[r]).get(k) == str(v) for k,v in spec.get('environment',{}).items()
                if v is not None), f'{r} — обнаружены изменения окружения до обновления')
    digest(r,old_digest)
readiness()
docker('exec', name('web'), 'nginx','-t')
pg = env(live['postgres'])
user = pg['POSTGRES_USER']
db = pg.get('POSTGRES_DB', 'genealogy')
require(db == 'genealogy', 'Неожиданная база данных')
schema = env(api).get('POSTGRES_SCHEMA') or 'public'
require(re.fullmatch('[a-z_][a-z0-9_]*',schema), 'Неожиданное имя схемы')
def query(sql):
    return docker('exec',name('postgres'),'psql','-XqAt','-v','ON_ERROR_STOP=1',
        '-U',user,'-d',db,'-c',f'SET search_path TO "{schema}"; SET statement_timeout=10000; '+sql,
        timeout=20)

def active():
    return int(query("SELECT count(*) FROM processing_jobs WHERE status IN ('queued','running');"))

schema_version = query('SELECT version_num FROM alembic_version ORDER BY version_num;')
require(schema_version, 'Нет версии схемы БД')
print('Версия схемы', schema_version, 'заданий в очереди и работе', active())

print('===== 3. Сборка без остановки сервисов =====')
for r,ocr in [('api','none'),('worker','rapidocr')]:
    docker('build','--target','backend','--build-arg','OCR_COMPONENTS='+ocr,
           '--label','org.opencontainers.image.revision='+revision,
           '-f','apps/api/Dockerfile','-t',new[r],'.',cwd=base,show=True,timeout=2400)
    docker('run','--rm','--network','none',new[r],'python','-m','pip','check',show=True)
    probe = 'from genealogy_api.pipeline import process; from genealogy_extraction.compatibility import runtime_implementation_digest; print(runtime_implementation_digest())'
    if r == 'worker':
        probe = 'import rapidocr; '+probe
    require(docker('run','--rm','--network','none',new[r],'python','-c',probe).splitlines()[-1]
            == new_digest, 'Сборка отличается от Semantic 4.1')
new_ids = {r:image_id(new[r]) for r in roles}

print('===== 4. Изолированная проверка продолжения Semantic 4.0 и 4.1 =====')
smoke = r"""
import json, tempfile, httpx
from pathlib import Path
from genealogy_extraction.core import ExtractionRequest
from genealogy_extraction.qwen import QwenClient, QwenSettings, SemanticPool
from genealogy_extraction.semantic import SemanticExtractor
from genealogy_extraction.semantic_queue import Store
from genealogy_extraction.semantic_resume import ContinueSemantic

class Journal(Store):
    def seconds_left(self):
        return 100
    def open(self, key, compatible_keys=()):
        self.key = key
        return self.update(key, lambda s: (s.get('plan'),list(s.get('rows',{}).values())))
    def save(self, rows, plan, progress):
        def write(s):
            if plan:
                s['plan'] = plan
            s.setdefault('rows',{}).update(rows)
        self.update(self.key,write)
    def reserve(self,tokens,role):
        pass

calls = []
def respond(req):
    path = req.url.path
    if path == '/slots':
        return httpx.Response(200,json=[{'is_processing':False}])
    if path == '/tokenize':
        return httpx.Response(200,json={'tokens':[0]*70})
    prompt = json.loads(req.content)['messages'][0]['content']
    if path == '/apply-template':
        return httpx.Response(200,json={'prompt':prompt})
    assert path == '/v1/chat/completions'
    calls.append(prompt.split()[1])
    return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{
        'content':'{"rows":[]}'}}],'usage':{'prompt_tokens':70,'completion_tokens':30}})

with tempfile.TemporaryDirectory() as td:
    pool = SemanticPool(database=Path(td)/'db', max_calls=1, endpoints=[
        dict(url='http://host-0.invalid', model='test-0', context_tokens=4096,
             max_tokens=2048, disable_qwen_thinking=True)])
    settings = QwenSettings(semantic_pool=pool,review_max_calls=0,semantic_version='4.0')
    request = ExtractionRequest(source_id='source',document_id='document',page_id='page',
        input_version_id='v1',document_type='other',text=(
        'Иван Петрович Кошкин родился 13 мая 1904 года. '
        'Он не был женат на Вере Ивановне Кошкиной. '
        'Вдова Анна Петровна Милая, архивная дата смерти неизвестна.'))
    def deliver():
        engine = SemanticExtractor(QwenClient(settings,transport=httpx.MockTransport(respond)))
        engine.semantic_store = Journal(pool)
        return engine.extract(request)
    try:
        deliver()
    except ContinueSemantic:
        pass
    else:
        raise RuntimeError('No automatic continuation')
    result = deliver()
    assert result.reviews[0].status == 'completed'
    assert [f.predicate for f in result.facts] == ['birth_date']
    assert result.diagnostics.termination_counts.get('retry_resumed_window_limit') == 1
    assert deliver().facts == result.facts and calls == ['constraint.','event.']
    print('SEMANTIC_RESUME_OK')
    settings = settings.model_copy(update={'semantic_version':'4.1','review_max_calls':1})
    request = request.model_copy(update={'text':'Иван Петрович Кошкин родился 13 мая 1904 года.'})
    calls.clear()
    def respond(req):
        path = req.url.path
        if path == '/slots':
            return httpx.Response(200,json=[{'is_processing':False}])
        if path == '/tokenize':
            return httpx.Response(200,json={'tokens':[0]*70})
        messages=json.loads(req.content)['messages']
        if path == '/apply-template':
            return httpx.Response(200,json={'prompt':messages[0]['content']})
        calls.append(len(messages))
        votes = {'uncertain':['F1']} if len(messages)==1 else {'confirmed':['F1']}
        return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{
            'content':json.dumps(votes)}}],'usage':{'prompt_tokens':70,'completion_tokens':30}})
    try:
        deliver()
    except ContinueSemantic:
        pass
    else:
        raise RuntimeError('No automatic batch continuation')
    result=deliver()
    if [f.predicate for f in result.facts]!=['birth_date'] or deliver().facts!=result.facts or calls!=[1,2]:
        raise RuntimeError('4.1 resume failure')
    if result.reviews[0].semantic_window.v4_revision != 6:
        raise RuntimeError('Unexpected evidence layout')
    from genealogy_extraction.semantic_life import place_value
    if place_value('родился в Казани', 'Казани') != 'Казань':
        raise RuntimeError('Russian morphology missing or incompatible')
    print('SEMANTIC_41_OK')
"""
docker('run','--rm','-i','--network','none',new['worker'],'python','-',input=smoke,show=True)

print('===== 5. Проверка нового Compose и создание резервной копии =====')
backup = root/'backups'/('pre-'+revision[:7]+'-'+stamp)
backup.mkdir(parents=True, mode=0o700)
print('Резервная копия', backup)
overlay = root/'deploy'/('compose.release-'+revision[:7]+'-'+stamp+'.json')
with overlay.open('x') as out:
    json.dump({'services':{r:{'image':new[r],'environment':{'GP_SEMANTIC_41':'1'}} for r in roles}},out,indent=2)
candidate = command + ['-f',str(overlay)]
expected = copy.deepcopy(before)
for r in roles:
    expected['services'][r]['image'] = new[r]
    expected['services'][r].setdefault('environment',{})['GP_SEMANTIC_41']='1'
require(render(candidate) == expected, 'Найдены изменения помимо трёх образов и флага 4.1')
print('COMPOSE_IMAGES_AND_FLAG_OK')
(backup/'previous.json').write_text(json.dumps(dict(command=command,old=old,ids=old_ids,
    new=new,new_ids=new_ids,overlay=str(overlay),source=source,schema=schema_version),indent=2))
with tarfile.open(backup/'compose.tar.gz','x:gz',dereference=True) as tar:
    for path in files+envfiles:
        tar.add(path,arcname=str(Path(path).relative_to(root)),recursive=False)
with tarfile.open(backup/'compose.tar.gz','r:gz') as tar:
    for path in files+envfiles:
        require(tar.extractfile(str(Path(path).relative_to(root))).read() == Path(path).read_bytes(),
                'Ошибка проверки архива Compose')
deadline = time.monotonic()+600
while active():
    require(time.monotonic() < deadline, 'Очередь GP занята более 10 минут. Сервисы не остановлены.')
    print('Ожидание завершения обработки документов GP…')
    time.sleep(10)
dump = backup/'genealogy.dump'
with dump.open('xb') as stream:
    sp.run(['docker','exec',name('postgres'),'pg_dump','-Fc','-U',user,'-d',db],
           stdout=stream,check=True,timeout=1200)
require(dump.stat().st_size>0, 'Пустой дамп')
with dump.open('rb') as stream:
    sp.run(['docker','exec','-i',name('postgres'),'pg_restore','-f','-'],
           stdin=stream,stdout=sp.DEVNULL,check=True,timeout=1200)
print('BACKUP_OK',dump,dump.stat().st_size,'bytes')
require(render(command)==before and render(candidate)==expected,'Compose изменился во время сборки')
for r in services:
    now=inspect(r)
    require(now['Id']==live[r]['Id'] and running(now),f'{r} изменился во время сборки')
for r in roles:
    require(image_id(old[r])==old_ids[r] and image_id(new[r])==new_ids[r],
            f'{r} — изменились теги во время сборки')
require(active()==0, 'Во время резервного копирования поступило новое задание. Повторите позже.')

def up(cmd,*names):
    docker(*cmd,'up','-d','--no-deps','--no-build','--pull','never','--wait',
           '--wait-timeout','150',*names,show=True,timeout=240)

def interrupted(signum,frame):
    raise InterruptedError(f'Получен сигнал {signum}')

signals = (signal.SIGINT,signal.SIGTERM,signal.SIGHUP)
for sig in signals:
    signal.signal(sig,interrupted)

print('===== 6. Переключение API, Worker и Dispatcher =====')
switched = False
try:
    # Block submissions before the final idle check. Web stays up for static files.
    docker(*command,'stop','-t','60','api','dispatcher',show=True,timeout=155)
    require(active()==0, 'При остановке API обнаружено новое задание')
    docker(*command,'stop','-t','120','worker',show=True,timeout=160)
    require(active()==0, 'Проверка простоя Worker не пройдена')
    switched = True
    up(candidate,'api')
    readiness()
    require(query('SELECT version_num FROM alembic_version ORDER BY version_num;')==schema_version,
            'Схема изменилась во время переключения')
    up(candidate,'worker','dispatcher')
    print('===== 7. Проверка запуска и стабильности =====')
    time.sleep(15)
    check_roles(new,new_ids,new_digest,True)
    logs=docker('logs','--tail','100',name('worker'),stderr=sp.STDOUT)
    require('Listening on ' in logs, 'Worker не подтвердил прослушивание очереди RQ')
    for r in ('web','postgres','redis'):
        now=inspect(r)
        require(now['Id']==live[r]['Id'] and running(now),r+' недоступен или пересоздан')
    reload_web()
    readiness()
except BaseException as exc:
    for sig in signals:
        signal.signal(sig,signal.SIG_IGN)
    print('DEPLOY_FAILED', type(exc).__name__, file=sys.stderr)
    print('===== Восстановление ecad685 =====', file=sys.stderr)
    try:
        # If new jobs arrived, let the current worker drain them before replacement.
        if switched:
            docker(*candidate,'stop','-t','60','api','dispatcher',show=True,timeout=155)
            current_worker=inspect('worker') if docker('ps','-aq','--filter',
                'name=^/'+name('worker')+'$') else None
            if current_worker and current_worker['State']['Running']:
                end=time.monotonic()+600
                while int(query("SELECT count(*) FROM processing_jobs WHERE status='running';")):
                    require(time.monotonic()<end, 'Worker всё ещё обрабатывает документ')
                    time.sleep(5)
                docker(*candidate,'stop','-t','120','worker',show=True,timeout=160)
        # Reuse the initial compose files and tags, without the new override.
        require(all(image_id(old[r])==old_ids[r] for r in roles), 'Старые теги изменились')
        up(command,'api')
        up(command,'worker','dispatcher')
        reload_web()
        check_roles(old,old_ids,old_digest,False)
        print('GP_ROLLBACK_OK — восстановлен ecad685',file=sys.stderr)
    except BaseException as recovery:
        print('GP_ROLLBACK_FAILED — проверьте состояние GP. Резервная копия',backup,
              file=sys.stderr)
        raise recovery from exc
    raise
print('GP_DEPLOY_OK', revision)
print('Файл релиза',overlay)
print('Резервная копия',backup)
PYTHON
