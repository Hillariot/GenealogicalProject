import { build } from 'esbuild';
import { writeFileSync, readFileSync, mkdirSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import os from 'node:os';
import assert from 'node:assert/strict';
const { chromium } = await import(
  process.env.PLAYWRIGHT_MODULE ? pathToFileURL(process.env.PLAYWRIGHT_MODULE).href : 'playwright'
);
import { mode, plugins, source } from './baseline.mjs';
const bundle = await build({
  plugins,
  stdin: {
    loader: 'tsx',
    resolveDir: process.cwd(),
    contents: `
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {TreeCanvas} from './src/tree/TreeCanvas';
import {buildGraph} from './src/tree/graph';
${mode === 'after' ? "import {fold,openBranches} from './src/tree/view';" : ''}
import {family,sizes,name} from './tests/families';
const root=createRoot(document.querySelector('main'))
window.sizes=sizes;
window.frame=()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>requestAnimationFrame(r))));
let graph,selected,focusRequest,folds;
function show(){
 flushSync(()=>root.render(<TreeCanvas folds={folds} graph={graph} selected={selected} central="n:m0" focusRequest={focusRequest} onSelect={id=>{selected=id;show()}} onEdge={()=>{}}/>))
}
window.draw=async n=>{
 flushSync(()=>root.render(null))
 const rows=family(n);
 const start=performance.now();
 graph=buildGraph(rows,{proposed:true,rejected:false})
 for(const node of graph.nodes){node.central=node.id==='n:m0';node.summary='1872 · Тверь';node.dates='1872';node.places='Тверь'}
 selected='n:m0';focusRequest=0;show();await frame();return performance.now()-start
}
window.search=async n=>{
 const start=performance.now();selected=graph.nodes.find(a=>a.label===name(n)&&a.endpoint==='m'+n).id;focusRequest++;show();await frame();return performance.now()-start
}
${
  mode === 'after'
    ? `
window.expand=async n=>{
 const all=graph;
 let leaf=3*Math.floor((graph.nodes.length-3)/3);if(leaf%15===0)leaf-=3;selected='n:m'+leaf;focusRequest++;
 folds=openBranches(selected);folds.up.add(selected);
 graph=fold(all,folds);if(graph.nodes.length>=all.nodes.length)throw Error('Expected hidden people');show();await frame();
 if(n===100)await window.capture();
 const start=performance.now();
 folds=openBranches();graph=fold(all,folds);show();await frame();
 return performance.now()-start
}
`
    : ''
}
window.move=async key=>{
 const canvas=document.querySelector('.tree-canvas')
 const times=[]
 for(let i=0;i<41;i++){
 const start=performance.now()
 canvas.dispatchEvent(new KeyboardEvent('keydown',{key:i%2?key:key==='+'?'-':'ArrowLeft',bubbles:true}))
 await new Promise(requestAnimationFrame)
 if(i)times.push(performance.now()-start)
 }
 return times
}
`,
  },
  write: false,
  bundle: true,
  jsx: 'automatic',
  define: { 'process.env.NODE_ENV': '"production"' },
  minify: true,
});
const browser = await chromium.launch({
  channel: 'msedge',
  args: ['--disable-background-networking', '--enable-precise-memory-info'],
});
try {
  const page = await browser.newPage({ viewport: { width: 1250, height: 850 } });
  const errors = [];
  page.on('pageerror', (e) => {
    errors.push(e.message);
    console.error(e.message);
  });
  await page.route('**/*', (r) => r.abort());
  await page.setContent('<main style="width:1200px;margin:12px auto"></main>');
  await page.addStyleTag({
    content: mode === 'before' ? source('src/styles.css') : readFileSync('src/styles.css', 'utf8'),
  });
  await page.addScriptTag({ content: bundle.outputFiles[0].text });
  const out = {
    cpu: os.cpus()[0].model,
    ram: os.totalmem(),
    browser: browser.version(),
    results: [],
  };
  const stats = (values) => {
    values.sort((a, b) => a - b);
    return [values[Math.floor(values.length / 2)], values[Math.ceil(0.95 * values.length) - 1]];
  };
  mkdirSync('graph-report', { recursive: true });
  const shot = async (label) => {
    await page.evaluate(() => window.frame());
    await page
      .locator('.tree-canvas')
      .screenshot({ path: 'graph-report/' + mode + '-' + label + '.png' });
  };
  await page.exposeFunction('capture', () =>
    page
      .locator('.tree-canvas')
      .screenshot({ path: 'graph-report/after-folded.png' })
      .then(() => true),
  );
  for (const n of await page.evaluate(() => window.sizes)) {
    const start = [],
      search = [];
    for (let i = 0; i < 7; i++) {
      start.push(await page.evaluate((n) => window.draw(n), n));
      if (!i && [10, 100, 1000].includes(n)) {
        await page.getByText('Вписать дерево', { exact: true }).click();
        await shot(n);
      }
      search.push(await page.evaluate((n) => window.search(n), n - 2));
    }
    if (n === 100) {
      await shot('search');
      await page.getByLabel('Увеличить дерево').click();
      await shot('detail');
      await page.getByLabel('Уменьшить дерево').click();
      for (const scale of ['mid', 'small']) {
        await page.getByLabel('Уменьшить дерево').click();
        await shot(scale);
      }
    }
    const pan = stats(await page.evaluate(() => window.move('ArrowRight'))),
      zoom = stats(await page.evaluate(() => window.move('+')));
    const sample = {
      n,
      start: stats(start),
      search: stats(search),
      pan,
      zoom,
      heap: await page.evaluate(() => performance.memory.usedJSHeapSize),
    };
    if (mode === 'after') {
      const expand = [];
      for (let i = 0; i < 7; i++)
        expand.push(await page.evaluate((n) => window.expand(n), i ? 0 : n));
      sample.expand = stats(expand);
    }
    console.log(sample);
    out.results.push(sample);
  }
  assert.deepEqual(errors, []);
  writeFileSync('graph-report/' + mode + '-browser.json', JSON.stringify(out, null, 2));
} finally {
  await browser.close();
}
