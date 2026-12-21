import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api, ApiError } from '../src/api/client';
import { TreePage } from '../src/pages/Tree';
import { relation } from './tree-fixtures';
import { card } from './relationship-fixtures';
import { multipage } from './ocr-fixtures';
import { researcher, viewer } from './fixtures';
import type { Core } from 'cytoscape';
let user = researcher;
vi.mock('../src/auth/AuthProvider', () => ({ useAuth: () => ({ user }) }));

const captured = vi.hoisted(() => ({
  engine: null as Core | null,
  resize: null as (() => void) | null,
}));
// Real graph engine and events; only its canvas renderer is replaced in JSDOM.
vi.mock('../src/tree/renderer', async (importOriginal) => {
  const original = await importOriginal<typeof import('../src/tree/renderer')>();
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
      captured.engine = cy;
      return cy;
    },
  };
});
const page = (rows = [relation('r1', 'm1', 'm2', { confidence_percent: 65 })]) => ({
  items: rows,
  total: rows.length,
  offset: 0,
  limit: 100,
  publication_threshold: 35,
});
beforeEach(() => {
  user = researcher;
  captured.engine = null;
  captured.resize = null;
  vi.stubGlobal(
    'ResizeObserver',
    class {
      constructor(notify: () => void) {
        captured.resize = notify;
      }
      observe() {}
      disconnect() {}
    },
  );
  vi.spyOn(api, 'graphRelationships').mockResolvedValue(page());
  vi.spyOn(api, 'mentions').mockResolvedValue({
    items: [card('m1'), card('m2')],
    total: 2,
    limit: 20,
    offset: 0,
  });
  vi.spyOn(api, 'mention').mockImplementation(async (id) => card(id));
  vi.spyOn(api, 'document').mockResolvedValue(multipage);
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});
function mount(path = '/tree') {
  const router = createMemoryRouter(
    [
      { path: '/tree', element: <TreePage /> },
      { path: '/mentions/:id', element: <h1>Существующая карточка</h1> },
      { path: '/relationships/:id', element: <h1>Существующая проверка связи</h1> },
    ],
    { initialEntries: [path] },
  );
  return { router, ...render(<RouterProvider router={router} />) };
}
async function ready() {
  await screen.findByRole('img');
  await waitFor(() => {
    expect(captured.engine).not.toBeNull();
    expect(captured.engine!.destroyed()).toBe(false);
    expect(captured.engine!.nodes().length).toBeGreaterThan(0);
  });
}
it('automatically chooses an accessible occurrence, renders the real engine, navigates and destroys it', async () => {
  const { router } = mount();
  await ready();
  expect(router.state.location.search).toContain('participant_id=m1');
  expect(screen.queryByLabelText(/ID участника/)).not.toBeInTheDocument();
  expect(captured.engine!.getElementById('n:m1').data('central')).toBe(true);
  const before = captured.engine!.zoom();
  fireEvent.click(screen.getByRole('button', { name: 'Увеличить дерево' }));
  expect(captured.engine!.zoom()).toBeGreaterThan(before);
  fireEvent.click(screen.getByRole('button', { name: 'Центрировать на участнике' }));
  expect(captured.engine!.zoom()).toBe(1);
  fireEvent.click(screen.getByRole('link', { name: 'Открыть карточку' }));
  await screen.findByRole('heading', { name: 'Существующая карточка' });
  expect(captured.engine!.destroyed()).toBe(true);
});
it('retains explicit selection across refreshed/reordered lists and uses mention_id rather than person_id', async () => {
  const { router } = mount('/tree?participant_id=m2');
  await ready();
  const chosen = { ...card('m2'), person_id: 'established-person-42' };
  vi.mocked(api.mention).mockResolvedValue(chosen);
  vi.mocked(api.mentions).mockResolvedValue({
    items: [card('new-first'), chosen],
    total: 2,
    limit: 20,
    offset: 0,
  });
  fireEvent.click(screen.getByRole('button', { name: 'Обновить дерево' }));
  await screen.findByText('Упоминание установленной личности', { selector: 'section p' });
  expect(router.state.location.search).toBe('?participant_id=m2');
  expect(api.mention).not.toHaveBeenCalledWith('established-person-42', expect.anything());
  expect(screen.getByLabelText('Относительно кого построить дерево')).toHaveValue('m2');
});
it('switches central person by name, changes the connected graph and keeps same-name people separate', async () => {
  vi.mocked(api.graphRelationships).mockResolvedValue(
    page([
      relation('a', 'm1', 'a', { confidence_percent: 70 }),
      relation('b', 'm2', 'b', { confidence_percent: 70 }),
    ]),
  );
  vi.mocked(api.mention).mockImplementation(async (id) => ({
    ...card(id),
    record: card('m1').record,
  }));
  mount();
  await ready();
  expect(captured.engine!.getElementById('e:a')).toHaveLength(1);
  expect(captured.engine!.getElementById('e:b')).toHaveLength(0);
  fireEvent.change(screen.getByLabelText('Относительно кого построить дерево'), {
    target: { value: 'm2' },
  });
  await waitFor(() => expect(captured.engine!.getElementById('e:b')).toHaveLength(1));
  expect(captured.engine!.getElementById('e:a')).toHaveLength(0);
  expect(captured.engine!.getElementById('n:m2').data('central')).toBe(true);
});
it('preserves all review states, uses the API confidence threshold and shows independent contradictions', async () => {
  vi.mocked(api.graphRelationships).mockResolvedValue({
    ...page([
      relation('high', 'm1', 'm2', { confidence_percent: 99, evidence: [{ contradictory: true }] }),
      relation('low', 'm1', 'm3', { confidence_percent: 45 }),
      relation('manual', 'm1', 'm4', {
        status: 'confirmed',
        confidence_percent: null,
        origin: 'manual',
      }),
      relation('rejected', 'm1', 'm5', { status: 'rejected' }),
    ]),
    publication_threshold: 50,
  });
  mount();
  await ready();
  expect(captured.engine!.edges()).toHaveLength(2);
  expect(captured.engine!.getElementById('e:high').style('line-style')).toBe('dashed');
  expect(captured.engine!.getElementById('e:high').data('label')).toContain('! Противоречия');
  act(() => {
    captured.engine!.getElementById('e:high').emit('tap');
  });
  const detail = await screen.findByRole('region', { name: 'Выбранная связь' });
  expect(within(detail).getByText('Предположение — требует проверки')).toBeVisible();
  expect(within(detail).getByText(/Оценка алгоритма: 99%/)).toBeVisible();
  expect(within(detail).queryByText('Подтверждено исследователем')).not.toBeInTheDocument();
  fireEvent.click(screen.getByText('Дополнительные параметры'));
  fireEvent.click(screen.getByLabelText('Показать предположения с низкой уверенностью'));
  fireEvent.click(screen.getByLabelText('Показать отклонённые связи'));
  await waitFor(() => expect(captured.engine!.edges()).toHaveLength(4));
  expect(captured.engine!.getElementById('e:rejected').style('line-style')).toBe('dotted');
});
it('refreshes authoritative state while preserving the explicit person and never reports hidden edges as absent', async () => {
  mount();
  await ready();
  vi.mocked(api.graphRelationships).mockResolvedValue(
    page([relation('r1', 'm1', 'm2', { status: 'confirmed' })]),
  );
  fireEvent.click(screen.getByRole('button', { name: 'Обновить дерево' }));
  await waitFor(() =>
    expect(captured.engine!.getElementById('e:r1').data('status')).toBe('confirmed'),
  );
  vi.mocked(api.graphRelationships).mockResolvedValue(
    page([relation('r1', 'm1', 'm2', { status: 'rejected' })]),
  );
  fireEvent.click(screen.getByRole('button', { name: 'Обновить дерево' }));
  await screen.findByText('Связи скрыты настройками просмотра');
  expect(
    screen.queryByText('Для этого человека родственные связи пока не найдены'),
  ).not.toBeInTheDocument();
  fireEvent.click(screen.getByText('Дополнительные параметры'));
  fireEvent.click(screen.getByLabelText('Показать отклонённые связи'));
  await waitFor(() =>
    expect(captured.engine!.getElementById('e:r1').style('line-style')).toBe('dotted'),
  );
});
it('distinguishes no people, an isolated person, name misses and a deliberate cleared choice', async () => {
  vi.mocked(api.graphRelationships).mockResolvedValue(page([]));
  const { router } = mount();
  await screen.findByText('Для этого человека родственные связи пока не найдены');
  expect(captured.engine!.nodes()).toHaveLength(1);
  expect(screen.getByRole('link', { name: 'Добавить связь вручную' })).toHaveAttribute(
    'href',
    expect.stringContaining('#manual-relationship'),
  );
  fireEvent.click(screen.getByRole('button', { name: 'Убрать выбор' }));
  await screen.findByText('Выберите человека из списка, чтобы построить дерево.');
  expect(router.state.location.search).toBe('');
  vi.mocked(api.mentions).mockResolvedValue({ items: [], total: 0, limit: 20, offset: 0 });
  fireEvent.change(screen.getByLabelText('Поиск по имени или фамилии'), {
    target: { value: 'Нет такого имени' },
  });
  await screen.findByText(/По этому имени ничего не найдено/);
  expect(screen.queryByText('В каталоге пока нет персон')).not.toBeInTheDocument();
});
it('keeps empty catalogue and failed catalogue separate and respects viewer actions', async () => {
  user = viewer;
  vi.mocked(api.mentions).mockResolvedValue({ items: [], total: 0, limit: 20, offset: 0 });
  vi.spyOn(api, 'documents').mockResolvedValue({ items: [], total: 0, limit: 20, offset: 0 });
  const view = mount();
  await screen.findByText('В каталоге пока нет персон');
  expect(screen.queryByRole('link', { name: 'Загрузить документы' })).not.toBeInTheDocument();
  expect(screen.queryByRole('link', { name: 'Добавить связь вручную' })).not.toBeInTheDocument();
  view.unmount();
  vi.mocked(api.mentions).mockRejectedValue(new Error('Каталог недоступен'));
  mount();
  await screen.findAllByText('Каталог недоступен');
  expect(screen.queryByText('В каталоге пока нет персон')).not.toBeInTheDocument();
});
it('does not replace a failed/forbidden explicit person with the first search result', async () => {
  vi.mocked(api.mention).mockRejectedValue(new ApiError(403, 'Нет доступа к записи'));
  const { router } = mount('/tree?participant_id=forbidden');
  await screen.findByText('Нет доступа к записи');
  expect(router.state.location.search).toBe('?participant_id=forbidden');
  expect(api.graphRelationships).not.toHaveBeenCalled();
  expect(screen.queryByText('В каталоге пока нет персон')).not.toBeInTheDocument();
});
it('reports tree errors, retries and aborts on unmount without showing stale graph data', async () => {
  vi.mocked(api.graphRelationships).mockRejectedValueOnce(new Error('API дерева недоступен'));
  const view = mount('/tree?participant_id=m1');
  await screen.findByText('API дерева недоступен');
  expect(screen.queryByRole('img')).not.toBeInTheDocument();
  vi.mocked(api.graphRelationships).mockImplementation(async () => new Promise(() => {}));
  fireEvent.click(screen.getByRole('button', { name: /Повторить запрос/ }));
  await waitFor(() => expect(api.graphRelationships).toHaveBeenCalledTimes(2));
  const signal = vi.mocked(api.graphRelationships).mock.calls[1][1]!;
  view.unmount();
  expect(signal.aborted).toBe(true);
});
it('supports canvas keyboard panning/zoom/fit and node events with an accessible card link', async () => {
  mount();
  await ready();
  await waitFor(() => {
    expect(captured.engine!.destroyed()).toBe(false);
    expect(captured.engine!.nodes()).toHaveLength(2);
  });
  const canvas = screen.getByRole('img');
  const before = captured.engine!.pan().x;
  fireEvent.keyDown(canvas, { key: 'ArrowRight' });
  expect(captured.engine!.pan().x).toBe(before + 100);
  const zoom = captured.engine!.zoom();
  fireEvent.keyDown(canvas, { key: '+' });
  expect(captured.engine!.zoom()).toBeGreaterThan(zoom);
  fireEvent.keyDown(canvas, { key: 'Home' });
  act(() => {
    captured.engine!.getElementById('n:m2').emit('tap');
  });
  await screen.findByRole('heading', { name: 'Иван', level: 3 });
  expect(screen.getByRole('link', { name: 'Открыть карточку' })).toHaveAttribute(
    'href',
    '/mentions/m2',
  );
  expect(captured.engine!.getElementById('n:m1').data('central')).toBe(true);
  expect(captured.engine!.edges('.tree-muted')).toHaveLength(0);
});

it('keeps the viewed area centered during a desktop/mobile resize without changing zoom or losing links', async () => {
  mount();
  await ready();
  const cy = captured.engine!;
  const before = { ...cy.pan() },
    zoom = cy.zoom();
  vi.spyOn(cy, 'width').mockReturnValue(501);
  vi.spyOn(cy, 'height').mockReturnValue(201);
  act(() => captured.resize!());
  expect(cy.pan()).toEqual({ x: before.x + 250, y: before.y + 100 });
  expect(cy.zoom()).toBe(zoom);
  expect(cy.nodes()).toHaveLength(2);
  expect(cy.edges()).toHaveLength(1);
});

it('automatically chooses within an inherited document scope rather than another accessible document', async () => {
  vi.spyOn(api, 'personCatalogue').mockResolvedValue({
    items: [
      {
        ...card('m2'),
        document_id: 'doc-2',
        catalogue: { surname: null, group: null, has_confirmed_relations: false },
      },
    ],
    total: 1,
    limit: 20,
    offset: 0,
  });
  const { router } = mount('/tree?document_id=doc-2');
  await ready();
  expect(new URLSearchParams(router.state.location.search).get('participant_id')).toBe('m2');
  expect(new URLSearchParams(router.state.location.search).get('document_id')).toBe('doc-2');
  expect(vi.mocked(api.personCatalogue).mock.calls[0][0].get('document_id')).toBe('doc-2');
});
it('does not describe an empty scoped document as an entirely empty accessible catalogue', async () => {
  vi.spyOn(api, 'personCatalogue').mockResolvedValue({ items: [], total: 0, limit: 20, offset: 0 });
  mount('/tree?document_id=doc-2');
  await screen.findByText('По этому документу доступные записи о людях не найдены');
  expect(screen.queryByText('В каталоге пока нет персон')).not.toBeInTheDocument();
  expect(api.graphRelationships).not.toHaveBeenCalled();
});

it('keeps the selected occurrence visible while its refresh is pending and the picker list finishes first', async () => {
  const { router } = mount('/tree?participant_id=m2');
  await ready();
  vi.mocked(api.mention).mockImplementation(async () => new Promise(() => {}));
  fireEvent.click(screen.getByRole('button', { name: 'Обновить дерево' }));
  await screen.findByText('Загружаем дерево…');
  await waitFor(() =>
    expect(screen.getByLabelText('Относительно кого построить дерево')).toBeEnabled(),
  );
  expect(screen.getByLabelText('Относительно кого построить дерево')).toHaveValue('m2');
  expect(router.state.location.search).toBe('?participant_id=m2');
  expect(screen.queryByRole('img')).not.toBeInTheDocument();
});

it('keeps the selected viewport during folds, reveals search hits and restores a hidden root', async () => {
  vi.mocked(api.graphRelationships).mockResolvedValue(
    page([
      relation('r1', 'm1', 'm2', { status: 'confirmed' }),
      relation('r2', 'm2', 'm3', { status: 'confirmed' }),
    ]),
  );
  mount('/tree?participant_id=m1');
  await ready();
  const cy = captured.engine!;
  cy.zoom(0.74);
  cy.pan({ x: 57, y: 82 });
  fireEvent.click(screen.getByRole('button', { name: 'Свернуть потомков' }));
  expect(cy.nodes()).toHaveLength(1);
  expect(cy.zoom()).toBeCloseTo(0.74);
  expect(cy.pan()).toEqual({ x: 57, y: 82 });
  fireEvent.change(screen.getByLabelText('Выбрать участника'), { target: { value: 'n:m3' } });
  expect(cy.nodes()).toHaveLength(3);
  expect(cy.zoom()).toBe(1);
  fireEvent.click(screen.getByRole('button', { name: 'Свернуть всё' }));
  expect(cy.nodes()).toHaveLength(1);
  fireEvent.click(screen.getByRole('button', { name: 'К центральной персоне' }));
  expect(cy.nodes()).toHaveLength(3);
  expect(cy.getElementById('n:m1').selected()).toBe(true);
  expect(cy.getElementById('n:m1').renderedPosition()).toEqual({ x: 0.5, y: 0.5 });
  expect(api.graphRelationships).toHaveBeenCalledTimes(1);
});
