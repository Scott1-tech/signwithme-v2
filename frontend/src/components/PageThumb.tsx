import { useEffect, useRef, useState } from 'react';
import * as pdfjs from 'pdfjs-dist';
import type { PDFDocumentProxy } from 'pdfjs-dist';

pdfjs.GlobalWorkerOptions.workerSrc = new URL('pdfjs-dist/build/pdf.worker.min.mjs', import.meta.url).toString();

/** The chosen file, opened in the browser. `null` until then, or when it cannot be. */
export function useLocalPdf(file: File | null): PDFDocumentProxy | null {
  const [doc, setDoc] = useState<PDFDocumentProxy | null>(null);
  useEffect(() => {
    setDoc(null);
    if (!file) return undefined;
    let cancelled = false;
    let task: ReturnType<typeof pdfjs.getDocument> | null = null;
    void file.arrayBuffer().then(async (bytes) => {
      if (cancelled) return;
      task = pdfjs.getDocument({ data: new Uint8Array(bytes), isEvalSupported: false });
      try {
        const opened = await task.promise;
        if (!cancelled) setDoc(opened);
      } catch {
        /* protected or damaged: the server says so in words */
      }
    });
    return () => {
      cancelled = true;
      void task?.destroy();
    };
  }, [file]);
  return doc;
}

const WIDTH = 130;

/** One page's picture, drawn only once it comes near the screen. */
export function PageThumb({ doc, page, turn = 0 }: { doc: PDFDocumentProxy; page: number; turn?: number }) {
  const holder = useRef<HTMLSpanElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const [near, setNear] = useState(false);

  useEffect(() => {
    if (!holder.current) return undefined;
    const observer = new IntersectionObserver(
      (entries) => entries.some((entry) => entry.isIntersecting) && setNear(true),
      { rootMargin: '300px' },
    );
    observer.observe(holder.current);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (!near) return undefined;
    let cancelled = false;
    let render: { cancel: () => void; promise: Promise<void> } | null = null;
    void doc
      .getPage(page)
      .then((loaded) => {
        const target = canvas.current;
        if (cancelled || !target) return undefined;
        const base = loaded.getViewport({ scale: 1 });
        const scale = (WIDTH * 2) / Math.max(base.width, base.height);
        const viewport = loaded.getViewport({ scale });
        target.width = Math.max(1, Math.floor(viewport.width));
        target.height = Math.max(1, Math.floor(viewport.height));
        const context = target.getContext('2d');
        if (!context) return undefined;
        render = loaded.render({ canvasContext: context, viewport, background: '#ffffff' });
        return render.promise;
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
      render?.cancel();
    };
  }, [doc, page, near]);

  return (
    <span className="tool-thumb" ref={holder} aria-hidden="true">
      <canvas ref={canvas} style={{ transform: `rotate(${turn}deg)` }} />
    </span>
  );
}
