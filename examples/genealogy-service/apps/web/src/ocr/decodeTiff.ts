export function decodeTiff(buffer: ArrayBuffer, signal: AbortSignal): Promise<Blob> {
  return new Promise((resolve, reject) => {
    const worker = new Worker(new URL('../workers/tiff.worker.ts', import.meta.url), {
      type: 'module',
    });
    const stop = () => {
      worker.terminate();
      signal.removeEventListener('abort', cancel);
      clearTimeout(timer);
    };
    const cancel = () => {
      stop();
      reject(new DOMException('Cancelled', 'AbortError'));
    };
    const timer = setTimeout(() => {
      stop();
      reject(new Error('Превышено время декодирования TIFF.'));
    }, 30000);
    if (signal.aborted) {
      cancel();
      return;
    }
    signal.addEventListener('abort', cancel, { once: true });
    worker.onerror = () => {
      stop();
      reject(new Error('Не удалось запустить просмотр TIFF.'));
    };
    worker.onmessage = (
      event: MessageEvent<{ width: number; height: number; data: ArrayBuffer; error?: string }>,
    ) => {
      stop();
      if (event.data.error) {
        reject(new Error(event.data.error));
        return;
      }
      if (signal.aborted) {
        reject(new DOMException('Cancelled', 'AbortError'));
        return;
      }
      const { width, height, data } = event.data;
      const canvas = document.createElement('canvas');
      canvas.width = width;
      canvas.height = height;
      const context = canvas.getContext('2d');
      if (!context) {
        reject(new Error('Просмотр TIFF недоступен в этом браузере.'));
        return;
      }
      context.putImageData(new ImageData(new Uint8ClampedArray(data), width, height), 0, 0);
      canvas.toBlob((blob) => {
        canvas.width = 0;
        canvas.height = 0;
        if (signal.aborted) reject(new DOMException('Cancelled', 'AbortError'));
        else if (blob) resolve(blob);
        else reject(new Error('Не удалось показать TIFF.'));
      }, 'image/png');
    };
    worker.postMessage(buffer, [buffer]);
  });
}
