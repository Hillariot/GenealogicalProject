import { afterAll, beforeAll, expect, it } from 'vitest';
import { spawn, spawnSync, type ChildProcess } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { mkdirSync, mkdtempSync } from 'node:fs';
import { resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { ApiClient } from '../../src/api/client';
import type { Document } from '../../src/api/types';

const root = resolve(import.meta.dirname, '../..');
const python = process.env.WEB_TEST_PYTHON || resolve(root, '../../../../.venv/Scripts/python.exe');
const password = randomBytes(24).toString('base64url');
let server: ChildProcess;
let origin: string;
let directory: string;
let startupLog = '';
const makeClient = () => new ApiClient((path, init) => fetch(origin + path, init));
beforeAll(async () => {
  mkdirSync(resolve(root, '.test-runtime'), { recursive: true });
  directory = mkdtempSync(resolve(root, '.test-runtime/backend-'));
  server = spawn(python, [resolve(root, 'tests/backend/fixture.py'), directory], {
    cwd: root,
    env: { ...process.env, GENEALOGY_WEB_TEST_PASSWORD: password },
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  server.stderr?.on('data', (chunk) => {
    startupLog += String(chunk);
  });
  origin = await new Promise<string>((resolve, reject) => {
    const timer = setTimeout(
      () => reject(new Error('Fixture startup timed out: ' + startupLog)),
      20000,
    );
    server.on('error', (error) => {
      clearTimeout(timer);
      reject(error);
    });
    server.on('exit', (code) => {
      clearTimeout(timer);
      if (code) reject(new Error('Fixture exited: ' + startupLog));
    });
    const lines = createInterface({ input: server.stdout! });
    lines.on('line', (line) => {
      try {
        const { port } = JSON.parse(line);
        if (port) {
          clearTimeout(timer);
          resolve('http://127.0.0.1:' + port);
        }
      } catch {
        /* backend logs */
      }
    });
  });
  for (let attempt = 0; attempt < 50; attempt++) {
    try {
      if ((await fetch(origin + '/health/live')).ok) return;
    } catch {
      /* lifespan starting */
    }
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error('Fixture did not become ready: ' + startupLog);
}, 30000);
afterAll(() => {
  server?.kill();
});
it('uses real FastAPI/OpenAPI, both roles, multipart upload, catalogue, page addition and job state transitions', async () => {
  const openapi = await (await fetch(origin + '/openapi.json')).json();
  for (const path of [
    '/api/v1/auth/login',
    '/api/v1/auth/me',
    '/api/v1/auth/logout',
    '/api/v1/documents',
    '/api/v1/documents/{document_id}/pages',
    '/api/v1/documents/{document_id}/jobs',
    '/api/v1/jobs/{job_id}',
  ])
    expect(openapi.paths[path]).toBeDefined();
  expect(
    openapi.paths['/api/v1/documents'].post.requestBody.content['multipart/form-data'].schema
      .required,
  ).toContain('file');
  const researcher = makeClient();
  const viewer = makeClient();
  expect((await researcher.login('web-test-researcher', password)).user.role).toBe('researcher');
  expect((await viewer.login('web-test-viewer', password)).user.role).toBe('viewer');
  // A real decodable 8x8 PNG, no OCR or synthetic processing handler.
  const image = Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFElEQVR4nGNUco5kwAaYsIoOWgkAmcUAzrD4498AAAAASUVORK5CYII=',
    'base64',
  );
  const payload = () => {
    const data = new FormData();
    data.set('file', new File([image], 'scan.png', { type: 'image/png' }));
    data.set('kind', 'metric_book');
    data.set('title', 'Тестовый источник');
    data.set('repository', 'Тестовый архив');
    data.set('fond', '123');
    data.set('inventory', '2');
    data.set('archive_file', '45а');
    data.set('archive_sheet', '2 об.');
    data.set('scan_number', '01');
    return data;
  };
  await expect(viewer.upload(payload())).rejects.toMatchObject({ status: 403 });
  const document = (await researcher.upload(payload())) as Document;
  expect(document.archive_reference).toMatchObject({
    repository: 'Тестовый архив',
    fond: '123',
    file: '45а',
  });
  expect((await viewer.documents('metric_book', 0)).items.map((item) => item.id)).toContain(
    document.id,
  );
  const page = new FormData();
  page.set('file', new File([image], 'second.png', { type: 'image/png' }));
  page.set('page_number', '2');
  await researcher.upload(page, document.id);
  expect((await viewer.document(document.id)).pages).toHaveLength(2);
  await expect(researcher.upload(page, document.id)).rejects.toMatchObject({ status: 409 });
  expect(await viewer.jobs(document.id)).toEqual([]);
  // Enqueue via the existing protected API; the processing worker remains disabled.
  const authResponse = await fetch(origin + '/api/v1/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ login: 'web-test-researcher', password }),
  });
  const { access_token } = await authResponse.json();
  const enqueued = await fetch(origin + '/api/v1/documents/' + document.id + '/process', {
    method: 'POST',
    headers: { Authorization: 'Bearer ' + access_token, 'Content-Type': 'application/json' },
    body: JSON.stringify({ kind: 'recognition' }),
  });
  expect(enqueued.status).toBe(202);
  const queued = await enqueued.json();
  expect((await viewer.jobs(document.id))[0]).toMatchObject({
    status: 'queued',
    processing_enabled: false,
  });
  for (const state of ['running', 'completed']) {
    const transition = spawnSync(
      python,
      [resolve(root, 'tests/backend/fixture.py'), directory, '--job', queued.id, '--state', state],
      { timeout: 15000, windowsHide: true, encoding: 'utf8' },
    );
    expect(transition.status, transition.stderr).toBe(0);
    expect((await viewer.job(queued.id)).status).toBe(state);
  }
  expect((await viewer.job(queued.id)).pipeline_status).toBe('incomplete_module_c');
  const bad = payload();
  bad.set('file', new File(['not an image'], 'bad.pdf', { type: 'application/pdf' }));
  await expect(researcher.upload(bad)).rejects.toMatchObject({ status: 415 });
  await viewer.logout();
  await expect(viewer.me()).rejects.toMatchObject({ status: 401 });
});
