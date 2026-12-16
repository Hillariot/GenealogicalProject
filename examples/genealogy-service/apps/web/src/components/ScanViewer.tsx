import { useEffect, useRef, useState } from 'react';
import { api, errorText, isAbort } from '../api/client';
import type { Page } from '../api/types';
import { decodeTiff } from '../ocr/decodeTiff';
import { ErrorBox } from './common';

export function ScanViewer({ page }: { page: Page }) {
  const [url, setUrl] = useState('');
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [frameSize, setFrameSize] = useState({ width: 0, height: 0 });
  const [scale, setScale] = useState(1);
  const [fit, setFit] = useState(true);
  const frame = useRef<HTMLDivElement>(null);
  const drag = useRef<{ x: number; y: number; left: number; top: number } | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    let objectUrl = '';
    setUrl('');
    setError('');
    setSize({ width: 0, height: 0 });
    setFit(true);
    void (async () => {
      try {
        const original = await api.image(page.document_id, page.id, controller.signal);
        const display =
          page.original_file.mime_type === 'image/tiff'
            ? await decodeTiff(await original.arrayBuffer(), controller.signal)
            : original;
        if (controller.signal.aborted) return;
        objectUrl = URL.createObjectURL(display);
        setUrl(objectUrl);
      } catch (error) {
        if (!controller.signal.aborted && !isAbort(error)) setError(errorText(error));
      }
    })();
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [page.document_id, page.id, retry]);
  useEffect(() => {
    const element = frame.current;
    if (!element) return;
    const resize = () => setFrameSize({ width: element.clientWidth, height: element.clientHeight });
    resize();
    const observer = new ResizeObserver(resize);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    if (fit && size.width && frameSize.width && frameSize.height) {
      setScale(
        Math.min(1, (frameSize.width - 32) / size.width, (frameSize.height - 32) / size.height),
      );
      if (frame.current) {
        frame.current.scrollLeft = 0;
        frame.current.scrollTop = 0;
      }
    }
  }, [fit, size, frameSize]);
  const zoom = (factor: number) => {
    setFit(false);
    setScale((value) => Math.min(8, Math.max(0.01, value * factor)));
  };
  return (
    <section className="scan-panel panel" aria-label="Оригинальный скан">
      <div className="scan-toolbar">
        <h2>Оригинал</h2>
        {page.pdf_original_url && (
          <a className="text-button" href={page.pdf_original_url} download>
            Скачать исходный PDF
          </a>
        )}
        <div role="group" aria-label="Масштаб скана">
          <button aria-label="Уменьшить" disabled={!url} onClick={() => zoom(1 / 1.25)}>
            −
          </button>
          <output aria-label="Текущий масштаб">{Math.round(scale * 100)}%</output>
          <button aria-label="Увеличить" disabled={!url} onClick={() => zoom(1.25)}>
            ＋
          </button>
          <button
            disabled={!url}
            onClick={() => {
              setFit(false);
              setScale(1);
              if (frame.current) {
                frame.current.scrollLeft = 0;
                frame.current.scrollTop = 0;
              }
            }}
          >
            100%
          </button>
          <button
            title="Показать скан целиком в области просмотра"
            disabled={!url}
            onClick={() => {
              setFit(true);
              setFrameSize((value) => ({ ...value }));
            }}
          >
            Скан целиком
          </button>
        </div>
      </div>
      {error && <ErrorBox message={error} retry={() => setRetry((value) => value + 1)} />}
      <div
        ref={frame}
        className="scan-viewport"
        role="region"
        aria-label={'Скан страницы ' + page.page_number}
        tabIndex={0}
        onPointerDown={(event) => {
          if (event.button !== 0 || !url) return;
          const element = event.currentTarget;
          element.setPointerCapture(event.pointerId);
          drag.current = {
            x: event.clientX,
            y: event.clientY,
            left: element.scrollLeft,
            top: element.scrollTop,
          };
        }}
        onPointerMove={(event) => {
          if (drag.current) {
            event.currentTarget.scrollLeft = drag.current.left - (event.clientX - drag.current.x);
            event.currentTarget.scrollTop = drag.current.top - (event.clientY - drag.current.y);
          }
        }}
        onPointerUp={(event) => {
          drag.current = null;
          if (event.currentTarget.hasPointerCapture(event.pointerId))
            event.currentTarget.releasePointerCapture(event.pointerId);
        }}
        onPointerCancel={() => {
          drag.current = null;
        }}
        onLostPointerCapture={() => {
          drag.current = null;
        }}
      >
        {!url && !error && (
          <p role="status" className="scan-loading">
            Загружаем защищённый скан…
          </p>
        )}
        {url && (
          <img
            src={url}
            alt={'Оригинальный скан страницы ' + page.page_number}
            draggable={false}
            style={
              size.width
                ? { width: size.width * scale, height: size.height * scale }
                : { visibility: 'hidden' }
            }
            onLoad={(event) =>
              setSize({
                width: event.currentTarget.naturalWidth,
                height: event.currentTarget.naturalHeight,
              })
            }
            onError={() => {
              setUrl('');
              setError('Браузер не смог показать изображение. Попробуйте загрузить его снова.');
            }}
          />
        )}
      </div>
      <p className="scan-caption">
        Перетаскивайте увеличенный скан или используйте полосы прокрутки и клавиши со стрелками.
        Оригинал не изменяется.
      </p>
    </section>
  );
}
