import { runPython } from './process';
import { beforeAll, afterAll, expect, it, vi } from 'vitest';
import { render, screen, waitFor, cleanup, fireEvent, configure } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { spawn, spawnSync, type ChildProcess } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { mkdirSync, mkdtempSync } from 'node:fs';
import { resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { App } from '../../src/App';
import { api } from '../../src/api/client';
vi.mock('../../src/tree/renderer', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../src/tree/renderer')>();
  const { default: cytoscape } = await import('cytoscape');
  return {
    ...original,
    createTreeRenderer: (
      _: HTMLElement,
      select: (id: string) => void,
      edge: (id: string) => void,
    ) => {
      const cy = cytoscape({
        headless: true,
        styleEnabled: true,
        style: original.treeStyle,
        minZoom: 0.002,
        maxZoom: 3,
      });
      cy.on('tap', 'node', (event) => select(event.target.id()));
      cy.on('tap', 'edge', (event) => edge(event.target.data('relationId')));
      return cy;
    },
  };
});
const web = resolve(import.meta.dirname, '../..');
const python = process.env.WEB_TEST_PYTHON || resolve(web, '../../../../.venv/Scripts/python.exe');
const password = randomBytes(20).toString('base64url');
const nativeFetch = globalThis.fetch;
configure({ asyncUtilTimeout: 15000 });
let child: ChildProcess;
let origin = '';
let root = '';
let errors = '';
beforeAll(async () => {
  mkdirSync(resolve(web, '.test-runtime'), { recursive: true });
  root = mkdtempSync(resolve(web, '.test-runtime/workflow-'));
  child = spawn(python, [resolve(web, 'tests/backend/fixture.py'), root], {
    cwd: web,
    env: { ...process.env, GENEALOGY_WEB_TEST_PASSWORD: password },
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stderr?.on('data', (chunk) => {
    errors += String(chunk);
  });
  origin = await new Promise<string>((done, reject) => {
    const timer = setTimeout(() => reject(new Error(errors || 'API startup timeout')), 180000);
    child.on('error', (error) => {
      clearTimeout(timer);
      reject(error);
    });
    child.on('exit', (code) => {
      if (code) {
        clearTimeout(timer);
        reject(new Error(errors));
      }
    });
    createInterface({ input: child.stdout! }).on('line', (line) => {
      try {
        const data = JSON.parse(line);
        if (data.port) {
          clearTimeout(timer);
          done('http://127.0.0.1:' + data.port);
        }
      } catch {
        /* logging */
      }
    });
  });
  for (let n = 0; n < 50; n++) {
    try {
      if ((await nativeFetch(origin + '/health/live')).ok) break;
    } catch {
      /* starting */
    }
    await new Promise((done) => setTimeout(done, 100));
  }
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      disconnect() {}
    },
  );
  URL.createObjectURL = vi.fn().mockReturnValue('blob:workflow');
  URL.revokeObjectURL = vi.fn();
  // JSDOM files use FileReader. Serialize test multipart for the real native HTTP transport.
  let cookie = '';
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    let body = init?.body;
    const headers = new Headers(init?.headers);
    if (body instanceof FormData) {
      const boundary = 'test-' + randomBytes(16).toString('hex');
      const chunks: Uint8Array[] = [];
      const encoder = new TextEncoder();
      for (const [key, value] of body.entries()) {
        chunks.push(
          encoder.encode(
            '--' +
              boundary +
              '\r\nContent-Disposition: form-data; name="' +
              key +
              '"' +
              (typeof value === 'string' ? '' : ' ; filename="' + value.name + '"') +
              '\r\n' +
              (typeof value === 'string' ? '' : 'Content-Type: ' + value.type + '\r\n') +
              '\r\n',
          ),
        );
        if (typeof value === 'string') chunks.push(encoder.encode(value));
        else
          chunks.push(
            new Uint8Array(
              await new Promise<ArrayBuffer>((done, reject) => {
                const reader = new FileReader();
                reader.onload = () => done(reader.result as ArrayBuffer);
                reader.onerror = () => reject(reader.error);
                reader.readAsArrayBuffer(value);
              }),
            ),
          );
        chunks.push(encoder.encode('\r\n'));
      }
      chunks.push(encoder.encode('--' + boundary + '--\r\n'));
      const joined = new Uint8Array(chunks.reduce((sum, item) => sum + item.length, 0));
      let offset = 0;
      for (const chunk of chunks) {
        joined.set(chunk, offset);
        offset += chunk.length;
      }
      body = joined;
      headers.set('Content-Type', 'multipart/form-data; boundary=' + boundary);
    }
    if (cookie) headers.set('Cookie', cookie);
    const response = await nativeFetch(origin + String(input), { ...init, headers, body });
    const value = response.headers.get('set-cookie');
    if (value) cookie = value.split(';')[0];
    return response;
  });
}, 240000);
afterAll(() => {
  cleanup();
  api.clearSession();
  if (process.platform === 'win32' && child?.pid) {
    spawnSync('taskkill', ['/PID', String(child.pid), '/T', '/F'], {
      windowsHide: true,
      timeout: 10000,
    });
  } else child?.kill();
  if (root)
    spawnSync(python, [resolve(web, 'tests/backend/fixture.py'), root, '--cleanup'], {
      windowsHide: true,
      timeout: 120000,
    });
  vi.unstubAllGlobals();
}, 240000);
function mount(path = '/documents') {
  return render(
    <RouterProvider
      router={createMemoryRouter([{ path: '*', element: <App /> }], { initialEntries: [path] })}
    />,
  );
}
async function login(role = 'researcher') {
  await screen.findByLabelText('Логин');
  await userEvent.type(screen.getByLabelText('Логин'), 'web-test-' + role);
  await userEvent.type(screen.getByLabelText('Пароль'), password);
  await userEvent.click(screen.getByRole('button', { name: /Войти в пространство/ }));
  await screen.findByRole('heading', { name: 'Архив документов' });
}
async function fixture(...args: string[]) {
  const result = await runPython(python, [resolve(web, 'tests/backend/fixture.py'), root, ...args]);
  expect(result.status, result.stderr).toBe(0);
}
it('uploads, corrects OCR, re-extracts frozen text, edits one fact and reopens persistent source-linked evidence', async () => {
  mount();
  await login();
  await userEvent.click(screen.getAllByRole('link', { name: /Загрузить документ/ }).at(-1)!);
  const bytes = Uint8Array.from(
    atob(
      'iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFElEQVR4nGNUco5kwAaYsIoOWgkAmcUAzrD4498AAAAASUVORK5CYII=',
    ),
    (c) => c.charCodeAt(0),
  );
  await userEvent.upload(
    screen.getByLabelText(/Скан документа/),
    new File([bytes], 'scan.png', { type: 'image/png' }),
  );
  await userEvent.type(screen.getByLabelText('Название документа'), 'Сквозной тест источника');
  // JSDOM does not implement native file-input constraint validation.
  fireEvent.submit(screen.getByRole('form', { name: 'Загрузить документ' }));
  await screen.findByRole('heading', { name: 'Сквозной тест источника' });
  const listing = await api.documents('', 0);
  const id = listing.items[0].id;
  await fixture('--seed-ocr', id);
  await userEvent.click(screen.getByRole('button', { name: 'Обновить историю' }));
  const editor = await screen.findByRole('textbox', { name: 'Текст страницы' });
  expect(editor).toHaveAttribute('readonly');
  await userEvent.click(screen.getByRole('button', { name: 'Вписать текст' }));
  await waitFor(() => {
    expect(editor).toBeEnabled();
    expect(editor).not.toHaveAttribute('readonly');
  });
  const text =
    'Петров Иван Петрович родился около 1861 года; место рождения: Тула. Буквы: ѣ, і, ѳ, ѵ.';
  await userEvent.clear(editor);
  await userEvent.type(editor, text);
  await userEvent.click(screen.getByRole('button', { name: 'Сохранить новую версию' }));
  await screen.findByText('Исправление сохранено новой версией. Исходный OCR доступен в истории.');
  await waitFor(() =>
    expect(screen.getByRole('button', { name: 'Повторно извлечь сведения' })).toBeEnabled(),
  );
  await userEvent.click(screen.getByRole('button', { name: 'Повторно извлечь сведения' }));
  await screen.findByText(
    'Повторное извлечение поставлено в очередь. Входные версии зафиксированы сервером.',
  );
  const job = (await api.jobs(id)).find(
    (item) => item.kind === 'extraction' && item.status === 'queued',
  )!;
  await fixture('--extract-job', job.id);
  await userEvent.click(screen.getByRole('button', { name: 'Обновить историю' }));
  await screen.findByRole('button', { name: 'Исправить Дата рождения' });
  await waitFor(() =>
    expect(screen.getByRole('button', { name: 'Исправить Дата рождения' })).toBeEnabled(),
  );
  await waitFor(() => {
    fireEvent.click(screen.getByRole('button', { name: 'Исправить Дата рождения' }));
    expect(screen.getByLabelText('Исправленное значение')).toBeVisible();
  });
  await waitFor(() => expect(screen.getByLabelText('Исправленное значение')).toBeEnabled());
  await userEvent.clear(screen.getByLabelText('Исправленное значение'));
  await userEvent.type(screen.getByLabelText('Исправленное значение'), '1862');
  await userEvent.click(screen.getByRole('button', { name: 'Сохранить исправление сведений' }));
  await screen.findByText(
    'Исправление сведений сохранено. Автоматический результат и источники сохранены.',
  );
  await waitFor(() => expect(screen.getByText('1862', { selector: '.fact-value' })).toBeVisible());
  const persisted = (await api.structured(id)).pages[0];
  expect(persisted.facts?.some((f) => (f.value as { value: string }).value === '1862')).toBe(false);
  const effective = persisted.review!.effective_facts.find(
    (f) => (f.value as { value: string }).value === '1862',
  )!;
  expect((effective.source_refs as { document_id: string }[])[0].document_id).toBe(id);
  cleanup();
  api.clearSession();
  mount('/documents/' + id);
  // The existing cookie restores this protected deep link after a full UI remount.
  await screen.findByRole('heading', { name: 'Сквозной тест источника' });
  expect(await screen.findByText('1862', { selector: '.fact-value' })).toBeVisible();
  expect(await screen.findByRole('textbox', { name: 'Текст страницы' })).toHaveValue(text);
  expect(screen.getByRole('textbox', { name: 'Текст страницы' })).toHaveAttribute('readonly');
  expect(screen.getByText('Автоматическое значение:', { exact: false })).toHaveTextContent('1861');
  expect(screen.getByText(/Зависимые предположения требуют пересмотра/)).toBeVisible();
}, 360000);

it('reviews persistent relationships, follows a source and retains a reviewed revision after correction/recompute', async () => {
  cleanup();
  api.clearSession();
  mount();
  await screen.findByRole('heading', { name: 'Архив документов' });
  await userEvent.click(screen.getAllByRole('link', { name: /Загрузить документ/ }).at(-1)!);
  const bytes = Uint8Array.from(
    atob(
      'iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFElEQVR4nGNUco5kwAaYsIoOWgkAmcUAzrD4498AAAAASUVORK5CYII=',
    ),
    (c) => c.charCodeAt(0),
  );
  await userEvent.upload(
    screen.getByLabelText(/Скан документа/),
    new File([bytes], 'relationship.png', { type: 'image/png' }),
  );
  await userEvent.type(screen.getByLabelText('Название документа'), 'C-02 проверка связи');
  fireEvent.submit(screen.getByRole('form', { name: 'Загрузить документ' }));
  await screen.findByRole('heading', { name: 'C-02 проверка связи' });
  const listing = await api.documents('', 0);
  const id = listing.items.find((doc) => doc.title === 'C-02 проверка связи')!.id;
  await fixture('--seed-relationships', id);
  await userEvent.click(screen.getByRole('link', { name: 'Родственные связи этого документа' }));
  await userEvent.click(await screen.findByRole('button', { name: 'Повторить анализ документа' }));
  await userEvent.click(await screen.findByRole('link', { name: 'Родитель → ребёнок' }));
  await screen.findByText('Предположение — требует проверки');
  await userEvent.click(screen.getByRole('button', { name: 'Открыть скан и исходный текст' }));
  await screen.findByRole('img', { hidden: true });
  expect(
    await screen.findByText('Петров Иван Петрович — сын Петров Петр Иванович.', {
      selector: 'pre',
    }),
  ).toBeVisible();
  await userEvent.type(
    screen.getByLabelText('Основание решения'),
    'Сверено с синтетическим источником',
  );
  await userEvent.click(screen.getByRole('button', { name: 'Подтвердить связь' }));
  await screen.findByText('Решение сохранено.');
  const relation = (await api.relationships(new URLSearchParams({ document_id: id }))).items[0];
  const reviewed = relation.reviewed_revision_id;
  const structured = (await api.structured(id)).pages[0];
  await api.correctStructured(id, {
    correction_id: crypto.randomUUID(),
    artifact_version_id: structured.artifact_version_id!,
    based_on_sha256: structured.review!.base_sha256,
    expected_revision: structured.review!.revision,
    operation: 'add_fact',
    target_id: relation.target_endpoint,
    predicate: 'birth_date',
    value: { value: '1860', precision: 'approximate', original: 'около 1860' },
    reason: 'Synthetic correction acceptance',
  });
  expect((await api.relationship(relation.id)).freshness).toBe('stale');
  await api.inferRelations(id);
  const updated = await api.relationship(relation.id);
  expect(updated.status).toBe('confirmed');
  expect(updated.reviewed_revision_id).toBe(reviewed);
  expect(updated.revision_id).not.toBe(reviewed);
  await userEvent.click(screen.getByRole('link', { name: 'Родственные связи' }));
  await userEvent.click(await screen.findByRole('link', { name: 'Родитель → ребёнок' }));
  await screen.findByText(
    'Новый результат алгоритма ещё не проверен. Решение относится к другой ревизии.',
  );
  await userEvent.click(screen.getByRole('button', { name: 'История решений и ревизий' }));
  await screen.findByText('Ревизий: 2; решений: 1');
}, 360000);

it('restores a cookie session, follows the OCR arrow, cancels and confirms deletion, then logs out', async () => {
  cleanup();
  await api.login('web-test-researcher', password);
  const bytes = Uint8Array.from(
    atob(
      'iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFElEQVR4nGNUco5kwAaYsIoOWgkAmcUAzrD4498AAAAASUVORK5CYII=',
    ),
    (c) => c.charCodeAt(0),
  );
  const form = new FormData();
  form.set('file', new File([bytes], 'delete-ui.png', { type: 'image/png' }));
  form.set('kind', 'metric_book');
  form.set('title', 'FIX-02 временный документ');
  const doc = await api.upload(form);
  api.clearSession();
  mount();
  await screen.findByRole('heading', { name: 'Архив документов' });
  await userEvent.click(
    await screen.findByRole('link', {
      name: 'Просмотреть распознанный текст: FIX-02 временный документ',
    }),
  );
  await screen.findByRole('heading', { name: 'FIX-02 временный документ' });
  await screen.findByText('Для этой страницы пока нет распознанного текста');
  await userEvent.click(screen.getByRole('link', { name: '← В каталог' }));
  await userEvent.click(
    await screen.findByRole('button', { name: 'Удалить: FIX-02 временный документ' }),
  );
  await screen.findByRole('dialog', { name: 'Удалить документ?' });
  await userEvent.click(screen.getByRole('button', { name: 'Отмена' }));
  expect((await api.document(doc.id)).id).toBe(doc.id);
  await userEvent.click(screen.getByRole('button', { name: 'Удалить: FIX-02 временный документ' }));
  await userEvent.click(screen.getByRole('button', { name: 'Удалить документ' }));
  await screen.findByText('Документ удалён.');
  await waitFor(() =>
    expect(
      screen.queryByRole('link', { name: 'FIX-02 временный документ' }),
    ).not.toBeInTheDocument(),
  );
  await expect(api.document(doc.id)).rejects.toMatchObject({ status: 404 });
  await userEvent.click(screen.getByRole('button', { name: 'Выйти' }));
  await screen.findByRole('heading', { name: 'Вход в архив' });
  const support = screen.getByRole('button', { name: 'support@barbarisnetwork.com' });
  const clipboardUser = userEvent.setup();
  await clipboardUser.click(support);
  expect(await navigator.clipboard.readText()).toBe('support@barbarisnetwork.com');
  cleanup();
  api.clearSession();
  mount();
  await screen.findByRole('heading', { name: 'Вход в архив' });
});

it('UX-02 chooses real indexed people, preserves both modes and saves server-verified provenance with viewer protection', async () => {
  cleanup();
  await api.login('web-test-researcher', password);
  const bytes = Uint8Array.from(
    atob(
      'iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFElEQVR4nGNUco5kwAaYsIoOWgkAmcUAzrD4498AAAAASUVORK5CYII=',
    ),
    (c) => c.charCodeAt(0),
  );
  const upload = new FormData();
  upload.set('file', new File([bytes], 'ux02.png', { type: 'image/png' }));
  upload.set('kind', 'metric_book');
  upload.set('title', 'UX-02 источник ручной связи');
  upload.set('repository', 'Тестовый архив');
  upload.set('fond', '57');
  const doc = await api.upload(upload);
  await fixture('--seed-relationships', doc.id);
  let cursor = '';
  do {
    const result = await api.indexMentions(cursor);
    cursor = result.next_after_page_id || '';
  } while (cursor);
  const people = await api.personCatalogue(
    new URLSearchParams({ document_id: doc.id, limit: '20' }),
  );
  const parent = people.items.find((person) =>
    person.record.record.mention.name.value?.includes('Петр Иванович'),
  )!;
  const child = people.items.find((person) =>
    person.record.record.mention.name.value?.includes('Иван Петрович'),
  )!;
  expect(parent).toBeDefined();
  expect(child).toBeDefined();
  mount('/relationships?document_id=' + encodeURIComponent(doc.id));
  await userEvent.click(await screen.findByRole('button', { name: 'Добавить связь' }));
  await waitFor(() => expect(screen.getByLabelText('Родитель')).toBeEnabled());
  await userEvent.selectOptions(screen.getByLabelText('Родитель'), parent.mention_id);
  await userEvent.selectOptions(screen.getByLabelText('Ребёнок'), child.mention_id);
  await userEvent.type(
    screen.getByLabelText('Основание связи / известный источник *'),
    'Иван назван сыном Петра на странице документа',
  );
  await userEvent.selectOptions(
    screen.getByLabelText('Страница документа-источника'),
    parent.page_id,
  );
  await userEvent.click(screen.getByRole('button', { name: 'Расширенный режим' }));
  await userEvent.type(screen.getByLabelText('Комментарий'), 'Проверены архивные реквизиты');
  await userEvent.click(screen.getByRole('button', { name: 'Простой режим' }));
  expect(screen.getByLabelText('Страница документа-источника')).toHaveValue(parent.page_id);
  expect(screen.getByLabelText('Родитель')).toHaveValue(parent.mention_id);
  await userEvent.click(screen.getByRole('button', { name: 'Сохранить связь' }));
  await screen.findByText('Связь сохранена. Открыть');
  const result = await api.relationships(new URLSearchParams({ document_id: doc.id }));
  const manual = result.items.find((relation) => relation.origin === 'manual')!;
  expect(manual).toBeDefined();
  expect(manual).toMatchObject({
    source_endpoint: parent.mention_id,
    target_endpoint: child.mention_id,
    direction: 'parent_to_child',
    status: 'confirmed',
    confidence_percent: null,
  });
  expect(manual.result.comment).toBe('Проверены архивные реквизиты');
  expect(manual.source_refs[0]).toMatchObject({
    document_id: doc.id,
    page_id: parent.page_id,
    input_version_id: parent.text_version_id,
    extraction_version_id: parent.extraction_version_id,
  });
  expect(manual.source_refs[0].quote).toBeTruthy();
  // UX-03: the actual form save must be visible in the tree without any inference call.
  cleanup();
  mount('/tree?participant_id=' + encodeURIComponent(parent.mention_id));
  await screen.findByRole('img', { name: /2 участников, 1 связей/ });
  expect(screen.getByLabelText('Относительно кого построить дерево')).toHaveValue(
    parent.mention_id,
  );
  await userEvent.selectOptions(
    screen.getByLabelText('Относительно кого построить дерево'),
    child.mention_id,
  );
  await waitFor(() =>
    expect(screen.getByLabelText('Относительно кого построить дерево')).toHaveValue(
      child.mention_id,
    ),
  );
  await screen.findByRole('img', { name: /2 участников, 1 связей/ });
  await userEvent.click(screen.getByRole('button', { name: 'Обновить дерево' }));
  await screen.findByRole('img', { name: /2 участников, 1 связей/ });
  expect(screen.getByLabelText('Относительно кого построить дерево')).toHaveValue(child.mention_id);
  await userEvent.click(screen.getByRole('link', { name: 'Открыть карточку' }));
  await waitFor(() =>
    expect(screen.getByRole('heading', { level: 2, name: /Петров Иван Петрович/ })).toBeVisible(),
  );
  expect(
    screen
      .getAllByRole('link')
      .some(
        (link) =>
          link.getAttribute('href') === '/documents/' + doc.id + '?page_id=' + child.page_id,
      ),
  ).toBe(true);

  const invalid = {
    request_id: crypto.randomUUID(),
    subject_mention_id: parent.mention_id,
    object_mention_id: parent.mention_id,
    relationship: {
      kind: 'parent' as const,
      adoption_basis: 'unspecified' as const,
      marital_status: 'unspecified' as const,
      parentage: 'unknown' as const,
    },
    assertion: 'Недопустимая связь',
  };
  await expect(api.manualRelation(invalid)).rejects.toMatchObject({ status: 422 });
  cleanup();
  await api.login('web-test-viewer', password);
  mount('/relationships/' + encodeURIComponent(manual.id));
  await screen.findByText('Добавлено исследователем · Оценка алгоритма отсутствует');
  expect(screen.queryByRole('button', { name: 'Подтвердить связь' })).not.toBeInTheDocument();
  expect(screen.queryByText('Добавить связь вручную')).not.toBeInTheDocument();
  await expect(
    api.manualRelation({
      ...invalid,
      request_id: crypto.randomUUID(),
      object_mention_id: child.mention_id,
    }),
  ).rejects.toMatchObject({ status: 403 });
}, 120000);

it('UX-03 automatically selects a person and retains all marriages and children of different spouses on the real API', async () => {
  cleanup();
  await api.login('web-test-researcher', password);
  const people = [];
  for (let i = 0; i < 3; i++) {
    const data = new FormData();
    const bytes = Uint8Array.from(
      atob(
        'iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFElEQVR4nGNUco5kwAaYsIoOWgkAmcUAzrD4498AAAAASUVORK5CYII=',
      ),
      (c) => c.charCodeAt(0),
    );
    data.set('file', new File([bytes], 'ux03-family.png', { type: 'image/png' }));
    data.set('kind', 'metric_book');
    data.set('title', 'UX-03 семья, документ ' + i);
    const doc = await api.upload(data);
    await fixture('--seed-relationships', doc.id);
    await api.indexMentions();
    const result = await api.personCatalogue(
      new URLSearchParams({ document_id: doc.id, limit: '20' }),
    );
    people.push(...result.items);
  }
  expect(new Set(people.map((person) => person.mention_id)).size).toBe(6);
  const center = people[0],
    spouseA = people[1],
    spouseB = people[2],
    childA = people[3],
    childB = people[4];
  const edges = [
    [center, spouseA, 'spouse'],
    [center, spouseB, 'spouse'],
    [center, childA, 'parent'],
    [spouseA, childA, 'parent'],
    [center, childB, 'parent'],
    [spouseB, childB, 'parent'],
  ] as const;
  const ids = [];
  for (const [a, b, kind] of edges) {
    const saved = await api.manualRelation({
      request_id: crypto.randomUUID(),
      subject_mention_id: a.mention_id,
      object_mention_id: b.mention_id,
      relationship: {
        kind,
        parentage: 'unknown',
        adoption_basis: 'unspecified',
        marital_status: 'unspecified',
      },
      assertion: 'Синтетическое локальное исследовательское утверждение UX-03',
      source_page_id: a.page_id,
    });
    ids.push(saved.id);
  }
  mount('/tree');
  await screen.findByRole('img');
  expect(
    (screen.getByLabelText('Относительно кого построить дерево') as HTMLSelectElement).value,
  ).toBeTruthy();
  cleanup();
  mount('/tree?participant_id=' + encodeURIComponent(center.mention_id));
  await screen.findByRole('img', { name: /5 участников, 6 связей/ });
  const real = await api.relationships(
    new URLSearchParams({
      include_low_confidence: 'true',
      include_rejected: 'true',
      include_stale: 'true',
      limit: '100',
    }),
  );
  expect(ids.every((id) => real.items.some((row) => row.id === id))).toBe(true);
  expect(screen.queryByText(/Замечания к структуре:/)).not.toBeInTheDocument();
  cleanup();
  await api.login('web-test-viewer', password);
  mount('/tree?participant_id=' + encodeURIComponent(center.mention_id));
  await screen.findByRole('img', { name: /5 участников, 6 связей/ });
  expect(screen.queryByRole('link', { name: 'Добавить связь вручную' })).not.toBeInTheDocument();
}, 120000);

it('UX-03 retains exactly 1000 connected people and all 999 links through real paginated API reads and the rendered graph', async () => {
  cleanup();
  await api.login('web-test-researcher', password);
  const data = new FormData();
  const bytes = Uint8Array.from(
    atob(
      'iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFElEQVR4nGNUco5kwAaYsIoOWgkAmcUAzrD4498AAAAASUVORK5CYII=',
    ),
    (c) => c.charCodeAt(0),
  );
  data.set('file', new File([bytes], 'ux03-scale.png', { type: 'image/png' }));
  data.set('kind', 'metric_book');
  data.set('title', 'UX-03 синтетические 1000 человек');
  const doc = await api.upload(data);
  await fixture('--seed-tree', doc.id);
  const people = await api.personCatalogue(
    new URLSearchParams({ document_id: doc.id, limit: '20' }),
  );
  expect(people.total).toBe(1000);
  const { loadTreeSnapshot } = await import('../../src/tree/load');
  const snapshot = await loadTreeSnapshot(
    doc.id,
    new AbortController().signal,
    people.items[0].mention_id,
  );
  expect(snapshot.rows).toHaveLength(999);
  expect(new Set(snapshot.rows.map((row) => row.id)).size).toBe(999);
  expect(
    new Set(snapshot.rows.flatMap((row) => [row.source_endpoint, row.target_endpoint])).size,
  ).toBe(1000);
  const { buildGraph } = await import('../../src/tree/graph');
  const graph = buildGraph(snapshot.rows, { proposed: true, rejected: true, lowConfidence: true });
  expect(graph.nodes).toHaveLength(1000);
  expect(graph.edges).toHaveLength(999);
  mount(
    '/tree?' +
      new URLSearchParams({ document_id: doc.id, participant_id: people.items[0].mention_id }),
  );
  await screen.findByRole(
    'img',
    { name: 'Генеалогический граф: 1000 участников, 999 связей' },
    { timeout: 90000 },
  );
  expect((screen.getByLabelText('Выбрать участника') as HTMLSelectElement).options).toHaveLength(
    1001,
  );
}, 180000);
