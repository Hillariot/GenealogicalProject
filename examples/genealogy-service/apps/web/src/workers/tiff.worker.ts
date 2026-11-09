import { tiffPixels } from '../ocr/tiffPixels';
self.onmessage = (event: MessageEvent<ArrayBuffer>) => {
  try {
    const { width, height, data } = tiffPixels(event.data);
    self.postMessage({ width, height, data: data.buffer }, { transfer: [data.buffer] });
  } catch {
    self.postMessage({
      error: 'Не удалось показать TIFF. Формат или сжатие не поддерживается декодером просмотра.',
    });
  }
};
