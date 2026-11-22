"""Run C-03.8 browser acceptance using the existing Web fixture and test scenario.

Requires installed Web node_modules, Node, Playwright/Edge and the explicitly
configured loopback *_test database. Synthetic OCR only; no real model or worker.
The generated scenario and evidence remain in the ignored .verification directory.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REVIEW_STEPS = r"""  assert.deepEqual(new Set([...result.items, ...secondResult.items].map(h => h.evidence.document_id)), new Set([doc.id,doc2.id]));
  writeFileSync(resolve(out, 'search-responses.json'), JSON.stringify({synthetic:true,documents:[doc.id,doc2.id],responses:[result,secondResult]},null,2));
  const mid = secondResult.items[0].evidence.mention_id;
  const refreshed = await fetch(origin + '/api/v1/mentions/' + mid + '/matches', {method:'POST', headers:{...headers,'Content-Type':'application/json'},body:'{}'});
  assert.equal(refreshed.status,200);
  assert((await refreshed.json()).match_ids.length > 0);
  await page.getByRole('link', { name: 'Проверить сохранённые соответствия' }).first().click();
  await page.getByRole('heading', { name: 'Совпадения упоминания' }).waitFor();
  await page.getByRole('link', {name:'Сравнить и проверить совпадение'}).first().click();
  await page.getByRole('heading', {name:'Проверка совпадения'}).waitFor();
  await page.getByRole('button', {name:'Подтвердить совпадение',exact:true}).click();
  await page.getByRole('heading', {name:'Совпадение подтверждено исследователем',exact:true}).waitFor();
  await page.getByText('Решение сохранено. Объединение персон не выполнялось.',{exact:true}).waitFor();
  await page.getByRole('button', {name:'Отклонить совпадение',exact:true}).click();
  await page.getByRole('heading', {name:'Совпадение отклонено',exact:true}).waitFor();
  await page.getByText('Решение сохранено. Объединение персон не выполнялось.',{exact:true}).waitFor();
  checks.push('two real uploaded synthetic documents; actual C-01 refresh and browser confirm/reject without merge');
  await page.goBack();
  await page.getByRole('heading', {name:'Совпадения упоминания'}).waitFor();
  await page.goBack();
  await page.getByRole('button', { name: 'Найти в архиве' }).waitFor();
"""

PROGRESS = r"""const checks = [];
mkdirSync(resolve(web,'../../../../.verification/c038-browser'),{recursive:true});
const progress = resolve(web,'../../../../.verification/c038-browser/progress.log');
writeFileSync(progress,'Starting synthetic acceptance\n');
checks.push = function(...values) { appendFileSync(progress,JSON.stringify(values)+'\n'); return Array.prototype.push.apply(this,values); };
let debugPage;
"""

CLOSING = r"""} catch (error) {
  appendFileSync(progress,String(error)+'\n');
  if(debugPage) {
    await debugPage.screenshot({path:resolve(web,'../../../../.verification/c038-browser/failure.png'),fullPage:true}).catch(()=>{});
    writeFileSync(resolve(web,'../../../../.verification/c038-browser/failure.txt'),await debugPage.locator('body').innerText().catch(()=>''));
  }
  throw error;
} finally {
  if (browser) await browser.close();
  for (const child of [vite,api]) {
    if(!child) continue;
    if(process.platform==='win32' && child.pid) spawnSync('taskkill',['/PID',String(child.pid),'/T','/F'],{windowsHide:true,timeout:10000,stdio:'ignore'});
    else child.kill();
  }
  runFixture('--cleanup');
}
"""


WRONG_DATE_STEPS = r"""  await page.getByLabel('Текст документа').fill('');
  await page.getByLabel('Фамилия', {exact:true}).fill('Петров');
  await page.getByText('Дополнительные фильтры', {exact:true}).click();
  await page.getByLabel('Точность даты').selectOption('exact');
  await page.getByLabel('Дата или начало периода').fill('1900');
  const mistakenRead = page.waitForResponse(r => r.url().endsWith('/api/v1/archive-search'));
  await page.getByRole('button', {name:'Найти в архиве'}).click();
  const mistaken = await (await mistakenRead).json();
  assert(mistaken.items.length > 0);
  const negative = mistaken.items.find(h => h.relevance.negatives.length > 0);
  assert(negative);
  await page.getByText('Обоснование релевантности', {exact:true}).first().click();
  await page.getByRole('heading', {name:'Противоречия',exact:true}).first().waitFor();
  await page.getByLabel('Условие даты').selectOption('required');
  const strictRead = page.waitForResponse(r => r.url().endsWith('/api/v1/archive-search'));
  await page.getByRole('button', {name:'Найти в архиве'}).click();
  const strict = await (await strictRead).json();
  assert.equal(strict.items.length,0);
  await page.getByRole('heading', {name:'Ничего не найдено'}).waitFor();
  writeFileSync(resolve(out,'wrong-assumption-responses.json'),JSON.stringify({synthetic:true,mistaken,strict},null,2));
  checks.push('wrong assumed birth date: visible contradictions, required date gives empty result');
  await page.getByLabel('Дата или начало периода').fill('');
  await page.getByLabel('Условие даты').selectOption('preferred');
  await page.getByLabel('Фамилия', {exact:true}).fill('');
  await page.getByText('Дополнительные фильтры', {exact:true}).click();
"""


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError("Upstream browser scenario changed; review the C-03.8 extension")
    return source.replace(old, new, 1)


def main():
    service = Path(__file__).resolve().parents[3]
    repository = service.parents[1]
    web = service / "apps/web"
    environment = os.environ.copy()
    raw = environment.get("GENEALOGY_WEB_TEST_POSTGRES_URL") or environment.get(
        "GENEALOGY_TEST_POSTGRES_URL"
    )
    if not raw:
        raise ValueError("Configure the guarded disposable PostgreSQL fixture")
    # The existing fixture validates loopback and *_test BEFORE any connection.
    environment["GENEALOGY_WEB_TEST_POSTGRES_URL"] = raw
    environment.setdefault("WEB_TEST_PYTHON", sys.executable)
    environment["PYTHONIOENCODING"] = "utf-8"
    environment["PYTHONPATH"] = os.pathsep.join(
        str(service / p)
        for p in (
            "apps/api/src",
            "services/search/src",
            "services/genealogy/src",
            "services/extraction/src",
            "services/recognition/src",
        )
    )
    node = shutil.which("node")
    if not node or not (web / "node_modules/vite/bin/vite.js").is_file():
        raise ValueError("Use installed Node and the existing locked Web dependencies")
    source = (web / "tests/browser/archive-search.mjs").read_text(encoding="utf-8")
    source = replace_once(
        source,
        "const web = resolve(import.meta.dirname, '../..');",
        "const web = " + json.dumps(str(web)) + ";",
    )
    source = replace_once(source, ".verification/c037-browser", ".verification/c038-browser")
    source = replace_once(
        source,
        "  runFixture('--seed-ocr', doc.id);",
        "  runFixture('--seed-ocr', doc.id);\n  const doc2 = await upload();\n  runFixture('--seed-ocr', doc2.id);",
    )
    begin = source.index(
        "  await page.getByRole('link', { name: 'Проверить сохранённые соответствия' }).first().click();"
    )
    end = source.index("  const oldEvidence = secondResult.items[0].evidence;", begin)
    source = source[:begin] + REVIEW_STEPS + source[end:]
    source = replace_once(
        source,
        "mkdirSync, mkdtempSync, writeFileSync",
        "mkdirSync, mkdtempSync, writeFileSync, appendFileSync",
    )
    source = replace_once(source, "const checks = [];\n", PROGRESS)
    source = replace_once(
        source,
        "  const page = await context.newPage();",
        "  const page = await context.newPage();\n  debugPage = page;\n  page.on('response',r=>{if(r.url().endsWith('/api/v1/archive-search')) appendFileSync(progress,'search HTTP '+r.status()+'\\n');});",
    )
    source = replace_once(
        source, "context.setDefaultTimeout(60000);", "context.setDefaultTimeout(30000);"
    )
    source = replace_once(
        source,
        "  await page.getByLabel('Текст документа').fill('несуществующееслово');",
        WRONG_DATE_STEPS
        + "  await page.getByLabel('Текст документа').fill('несуществующееслово');",
    )
    closing = source.index("} finally {\n  if (browser)")
    source = source[:closing] + CLOSING
    output = repository / ".verification/c038-browser.mjs"
    output.parent.mkdir(exist_ok=True)
    temporary = output.with_suffix(".mjs.tmp")
    temporary.write_text(source, encoding="utf-8")
    temporary.replace(output)
    return subprocess.run(
        [node, str(output)], cwd=web, env=environment, shell=False, timeout=300
    ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
