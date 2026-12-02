import { useLayoutEffect, useRef, type ReactNode } from 'react';
import { createPortal } from 'react-dom';

/**
 * Sejda: the selected object's toolbar floats right above it (below it when
 * there is no room above), follows it while the page scrolls, zooms or the
 * object is dragged, and never covers it. Drawn with fixed coordinates in the
 * workspace element (not inside the page), so no page or panel clips it.
 */
export function FloatAbove({
  anchor,
  children,
  gap = 12,
  testId,
  below = false,
}: {
  /** CSS selector of the element the toolbar belongs to. */
  anchor: string;
  children: ReactNode;
  gap?: number;
  testId?: string;
  /** Right under the anchor instead (a strip under a toolbar). */
  below?: boolean;
}) {
  const ref = useRef<HTMLDivElement | null>(null);

  useLayoutEffect(() => {
    let frame = 0;
    let last = '';
    const place = () => {
      frame = window.requestAnimationFrame(place);
      const box = ref.current;
      const target = document.querySelector(anchor);
      if (!box) return;
      if (!target) {
        box.style.visibility = 'hidden';
        return;
      }
      const rect = target.getBoundingClientRect();
      const width = box.offsetWidth;
      const height = box.offsetHeight;
      const viewW = document.documentElement.clientWidth;
      const viewH = document.documentElement.clientHeight;
      // Keep clear of the app's top bar: below the object when it is too close to the top.
      const topLimit = 64;
      let top = rect.top - height - gap;
      let side = 'above';
      if (below || (top < topLimit && rect.bottom + gap + height <= viewH - 4)) {
        top = rect.bottom + gap;
        side = 'below';
      }
      top = Math.max(4, Math.min(top, viewH - height - 4));
      const left = Math.max(8, Math.min(rect.left, viewW - width - 8));
      // Above: pinned by its BOTTOM edge, so a pop-over opening or closing in
      // it (it grows or shrinks) never moves the row under the pointer.
      const bottom = Math.round(viewH - (rect.top - gap));
      const key = `${Math.round(left)},${side === 'above' ? `b${bottom}` : Math.round(top)},${side}`;
      if (key === last) return;
      last = key;
      box.style.left = `${Math.round(left)}px`;
      if (side === 'above') {
        box.style.top = 'auto';
        box.style.bottom = `${bottom}px`;
      } else {
        box.style.bottom = 'auto';
        box.style.top = `${Math.round(top)}px`;
      }
      box.style.visibility = 'visible';
      box.dataset.side = side;
    };
    place();
    return () => window.cancelAnimationFrame(frame);
  }, [anchor, gap, below]);

  return createPortal(
    <div ref={ref} className="tb-float" data-testid={testId} style={{ visibility: 'hidden' }}>
      {children}
    </div>,
    // Inside the workspace (still `position: fixed`): its theme tokens and
    // its scoped styles (pop-overs such as «Style ▾») apply here too.
    document.querySelector('[data-testid="workspace"]') ?? document.body,
  );
}
