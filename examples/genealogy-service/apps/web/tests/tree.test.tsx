import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { api } from '../src/api/client';
import { TreePage } from '../src/pages/Tree';
import { relation } from './tree-fixtures';
import type { Core } from 'cytoscape';
const captured = vi.hoisted(() => ({ engine: null as Core | null }));
// Keep real graph engine, styles and events; only replace the browser canvas renderer.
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
afterEach(() => vi.restoreAllMocks());
function mount() {
  return render(
    <MemoryRouter initialEntries={['/tree']}>
      <Routes>
        <Route path="/tree" element={<TreePage />} />
        <Route path="/mentions/:id" element={<h1>Существующая карточка</h1>} />
        <Route path="/relationships/:id" element={<h1>Существующая проверка связи</h1>} />
      </Routes>
    </MemoryRouter>,
  );
}
it('renders API data, selects real canvas nodes, zooms, navigates and destroys its engine', async () => {
  vi.spyOn(api, 'relationships').mockResolvedValue({
    items: [relation()],
    total: 1,
    limit: 100,
    offset: 0,
    publication_threshold: 35,
  });
  mount();
  await screen.findByRole('img', { name: /2 участников, 1 связей/ });
  fireEvent.change(screen.getByLabelText('Выбрать участника'), { target: { value: 'n:m1' } });
  expect(captured.engine!.getElementById('n:m1').selected()).toBe(true);
  const before = captured.engine!.zoom();
  fireEvent.click(screen.getByRole('button', { name: 'Увеличить дерево' }));
  expect(captured.engine!.zoom()).toBeGreaterThan(before);
  fireEvent.click(screen.getByRole('button', { name: 'Центрировать на участнике' }));
  expect(captured.engine!.zoom()).toBe(1);
  fireEvent.click(screen.getByRole('link', { name: 'Открыть карточку' }));
  await screen.findByRole('heading', { name: 'Существующая карточка' });
  expect(captured.engine!.destroyed()).toBe(true);
});
it('refreshes proposed → confirmed → rejected from authoritative API without a duplicated decision UI', async () => {
  const spy = vi.spyOn(api, 'relationships');
  const page = (status: 'proposed' | 'confirmed' | 'rejected') => ({
    items: [relation('r1', 'm1', 'm2', { status })],
    total: 1,
    limit: 100,
    offset: 0,
    publication_threshold: 35,
  });
  spy.mockResolvedValue(page('proposed'));
  mount();
  await screen.findByRole('img');
  expect(screen.getByLabelText('Показать предполагаемые связи')).toBeChecked();
  expect(captured.engine!.getElementById('e:r1').style('line-style')).toBe('dashed');
  spy.mockResolvedValue(page('confirmed'));
  fireEvent.click(screen.getByRole('button', { name: 'Обновить дерево' }));
  await waitFor(() =>
    expect(captured.engine!.getElementById('e:r1').data('status')).toBe('confirmed'),
  );
  expect(captured.engine!.getElementById('e:r1').style('line-style')).toBe('solid');
  spy.mockResolvedValue(page('rejected'));
  fireEvent.click(screen.getByRole('button', { name: 'Обновить дерево' }));
  await screen.findByText(/Связей для дерева нет/);
  fireEvent.click(screen.getByLabelText('Показать отклонённые связи'));
  await screen.findByRole('img');
  expect(captured.engine!.getElementById('e:r1').style('line-style')).toBe('dotted');
  fireEvent.change(screen.getByLabelText('Выбрать участника'), { target: { value: 'n:m1' } });
  fireEvent.click(screen.getByRole('link', { name: /Родитель → ребёнок · Отклонено/ }));
  await screen.findByRole('heading', { name: 'Существующая проверка связи' });
});
it('reports errors, retries and aborts on unmount', async () => {
  const spy = vi.spyOn(api, 'relationships').mockRejectedValueOnce(new Error('API недоступен'));
  const view = mount();
  await screen.findByText('API недоступен');
  spy.mockImplementation(async (_, signal) => {
    expect(signal).toBeDefined();
    return new Promise(() => {});
  });
  fireEvent.click(screen.getByRole('button', { name: /Повторить/ }));
  await waitFor(() => expect(spy).toHaveBeenCalledTimes(2));
  const signal = spy.mock.calls[1][1]!;
  view.unmount();
  expect(signal.aborted).toBe(true);
});
