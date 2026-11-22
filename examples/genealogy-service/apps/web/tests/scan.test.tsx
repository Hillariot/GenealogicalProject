import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { ScanViewer } from '../src/components/ScanViewer';
import { api } from '../src/api/client';
import { decodeTiff } from '../src/ocr/decodeTiff';
import { tiffPixels } from '../src/ocr/tiffPixels';
import { Blob as NodeBlob } from 'node:buffer';
import { page1, page2 } from './ocr-fixtures';
vi.mock('../src/ocr/decodeTiff', () => ({ decodeTiff: vi.fn() }));
beforeEach(() => {
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      disconnect() {}
    },
  );
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(500);
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
  URL.createObjectURL = vi.fn().mockReturnValue('blob:scan-1');
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(api, 'image').mockResolvedValue(new Blob(['original'], { type: 'image/png' }));
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});
it('fetches the selected protected scan, fits/zooms without distortion, and revokes Blob URLs on page change', async () => {
  const { rerender, unmount } = render(<ScanViewer page={page1} />);
  const image = await screen.findByRole('img', { hidden: true });
  expect(api.image).toHaveBeenCalledWith('doc-1', 'page-1', expect.any(AbortSignal));
  expect(image).toHaveAttribute('src', 'blob:scan-1');
  Object.defineProperty(image, 'naturalWidth', { value: 1000 });
  Object.defineProperty(image, 'naturalHeight', { value: 2000 });
  fireEvent.load(image);
  expect(image).toHaveStyle({ width: '284px', height: '568px' });
  fireEvent.click(screen.getByRole('button', { name: 'Увеличить' }));
  expect(image).toHaveStyle({ width: '355px', height: '710px' });
  fireEvent.click(screen.getByRole('button', { name: '100%' }));
  expect(image).toHaveStyle({ width: '1000px', height: '2000px' });
  fireEvent.click(screen.getByRole('button', { name: 'Скан целиком' }));
  expect(image).toHaveStyle({ width: '284px', height: '568px' });
  const firstSignal = vi.mocked(api.image).mock.calls[0][2];
  rerender(<ScanViewer page={page2} />);
  await waitFor(() =>
    expect(api.image).toHaveBeenCalledWith('doc-1', 'page-2', expect.any(AbortSignal)),
  );
  expect(firstSignal?.aborted).toBe(true);
  expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:scan-1');
  unmount();
});
it('allows pointer panning in the enlarged scan', async () => {
  vi.stubGlobal('PointerEvent', MouseEvent);
  render(<ScanViewer page={page1} />);
  await screen.findByRole('img', { hidden: true });
  const region = screen.getByRole('region', { name: 'Скан страницы 1' });
  region.setPointerCapture = vi.fn();
  region.hasPointerCapture = vi.fn().mockReturnValue(true);
  region.releasePointerCapture = vi.fn();
  region.scrollLeft = 50;
  region.scrollTop = 70;
  fireEvent.pointerDown(region, { button: 0, clientX: 100, clientY: 100 });
  fireEvent.pointerMove(region, { clientX: 80, clientY: 90 });
  expect(region.scrollLeft).toBe(70);
  expect(region.scrollTop).toBe(80);
  fireEvent.pointerUp(region);
  expect(region.releasePointerCapture).toHaveBeenCalled();
});
it('decodes TIFF for display in a worker boundary and cancels outstanding image loads', async () => {
  const original = new NodeBlob([new Uint8Array([1, 2, 3])], { type: 'image/tiff' });
  vi.mocked(api.image).mockResolvedValue(original as unknown as Blob);
  vi.mocked(decodeTiff).mockResolvedValue(new Blob(['display'], { type: 'image/png' }));
  const { unmount } = render(
    <ScanViewer
      page={{ ...page1, original_file: { ...page1.original_file, mime_type: 'image/tiff' } }}
    />,
  );
  await screen.findByRole('img', { hidden: true });
  expect(vi.mocked(decodeTiff).mock.calls[0][0].byteLength).toBe(3);
  expect(vi.mocked(decodeTiff).mock.calls[0][1]).toBeInstanceOf(AbortSignal);
  const signal = vi.mocked(api.image).mock.calls[0][2];
  unmount();
  expect(signal?.aborted).toBe(true);
  expect(new Uint8Array(await original.arrayBuffer())).toEqual(new Uint8Array([1, 2, 3]));
});
it('reports image errors without leaving a broken successful preview', async () => {
  vi.mocked(api.image).mockRejectedValue(new Error('Нет доступа к скану'));
  render(<ScanViewer page={page1} />);
  expect(await screen.findByRole('alert')).toHaveTextContent('Нет доступа к скану');
  expect(screen.queryByRole('img')).not.toBeInTheDocument();
});
it('decodes an actual TIFF raster without mutating input bytes', () => {
  const binary = atob(
    'SUkqAAgAAAAKAAABBAABAAAAAgAAAAEBBAABAAAAAwAAAAIBAwADAAAAhgAAAAMBAwABAAAAAQAAAAYBAwABAAAAAgAAABEBBAABAAAAjAAAABUBAwABAAAAAwAAABYBBAABAAAAAwAAABcBBAABAAAAEgAAABwBAwABAAAAAQAAAAAAAAAIAAgACAAiQ1kiQ1kiQ1kiQ1kiQ1kiQ1k=',
  );
  const data = Uint8Array.from(binary, (c) => c.charCodeAt(0));
  const before = new Uint8Array(data);
  const raster = tiffPixels(data.buffer);
  expect(raster.width).toBe(2);
  expect(raster.height).toBe(3);
  expect([...raster.data.slice(0, 4)]).toEqual([34, 67, 89, 255]);
  expect(data).toEqual(before);
});
