import { useEffect, useLayoutEffect, useRef, type CSSProperties, type KeyboardEvent, type PointerEvent as ReactPointerEvent } from 'react';
import { unrotateVector, type Quarter } from '../../lib/viewport';
import { liveFaceOf, livePartsOf, liveTop, partCss, type PageFonts } from './liveStyle';
import type { BoxPt, StyleOverride } from './textOps';
import type { EditableBlock, TextStyle } from './useServerTextModel';

/**
 * F1b: the editor on one block of the PDF's own text (EDITOR-V2-PLAN §7).
 *
 * A plain-text `contenteditable` laid exactly over the block: same left
 * edge, first baseline on the PDF's first baseline, set in the fonts the
 * SERVER will print it in (the PDF's own, else the bundled look-alike; see
 * `liveStyle`), a bold label still bold beside its value -- so what is typed
 * is where and how it will be printed. What it is NOT: a box painted over the page. Under it the page
 * is the server's preview WITHOUT this block (`…/preview?hide=<block>`), and
 * until that preview is painted a mask of the paper's own colour stands in.
 *
 * Keys: Enter = done (Shift+Enter = a new line), Esc = done too -- like
 * Sejda, leaving the editor by Enter, Esc or a click elsewhere always KEEPS
 * what was typed (Undo takes it back); Ctrl+B / Ctrl+I = bold / italic of the
 * block, Backspace / Delete / Shift+arrows / Ctrl+arrows = the browser's own.
 * Paste is plain text, NFC. Nothing typed here reaches the workspace's
 * one-letter shortcuts.
 *
 * `hug` (the box is the editor's own, widened to the page margin -- see
 * `autoBoxFor`): the frame is as wide as its text, so typing more simply
 * extends the line to the right, and it wraps only where the box ends.
 */

interface Props {
  block: EditableBlock;
  scale: number;
  /** ROTFIX: the page's own `/Rotate` -- the editor lives in the (turned) unrotated layer. */
  turn?: Quarter;
  /** The text the editor starts with (the block's own, or its op's). */
  initialText: string;
  /** Selected when it opens ([start, end) in `initialText`). */
  initialSelection: [number, number];
  style: TextStyle;
  /** What the toolbar changed (null: the line looks as it was). */
  override: StyleOverride | null;
  fonts: PageFonts;
  box: BoxPt;
  /** The box was not set by hand: the frame hugs the text and grows up to `box.w`. */
  hug?: boolean;
  /** The block may be moved (the toolbar's ✥ Move). */
  moving: boolean;
  pageWidth: number;
  pageHeight: number;
  onText: (text: string) => void;
  onCommit: (text: string) => void;
  onToggle: (which: 'bold' | 'italic') => void;
  /** A new box (moved / widened by hand). */
  onBox: (box: BoxPt) => void;
  /** The owner reads the text / gives the focus back through this (toolbar, outside click). */
  handleRef?: React.MutableRefObject<EditorHandle | null>;
}

/** The editor's text: text nodes as they are, a `<br>` or a block element = a new line. */
export function readEditable(root: HTMLElement | null): string {
  if (!root) return '';
  let out = '';
  const walk = (node: Node) => {
    node.childNodes.forEach((child) => {
      if (child.nodeType === Node.TEXT_NODE) out += (child as Text).data;
      else if (child.nodeName === 'BR') out += '\n';
      else {
        const block = /^(DIV|P)$/.test(child.nodeName);
        if (block && out && !out.endsWith('\n')) out += '\n';
        walk(child);
      }
    });
  };
  walk(root);
  return out.replace(/\r\n?/g, '\n');
}

export interface EditorHandle {
  read(): string;
  focus(): void;
  element(): HTMLDivElement | null;
}

export function TextBlockEditor({
  block,
  scale,
  turn = 0,
  initialText,
  initialSelection,
  style,
  override,
  fonts,
  box,
  hug = false,
  moving,
  pageWidth,
  pageHeight,
  onText,
  onCommit,
  onToggle,
  onBox,
  handleRef,
}: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const frameRef = useRef<HTMLDivElement>(null);
  if (handleRef) {
    handleRef.current = {
      read: () => readEditable(ref.current),
      focus: () => ref.current?.focus({ preventScroll: true }),
      element: () => ref.current,
    };
  }
  const px = (value: number) => value * scale;
  const lineHeight = block.rowGap ?? 1.2 * style.size;
  const baseline = block.firstBaseline + (box.y - block.bbox.y);
  // The line itself: the style its first character has.
  const face = liveFaceOf(block, Math.max(0, block.charStyle[0] ?? 0), override, fonts);
  const top = liveTop(face, baseline, lineHeight, scale);

  // The text is set ONCE: re-rendering it from props would throw the caret away.
  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return;
    element.replaceChildren(
      ...livePartsOf(block, initialText).map((part) => {
        const span = document.createElement('span');
        span.dataset.style = String(part.style);
        span.textContent = part.text;
        return span;
      }),
    );
    element.focus({ preventScroll: true });
    const selection = window.getSelection();
    if (!selection) return;
    const range = document.createRange();
    const place = (offset: number, set: (node: Node, at: number) => void) => {
      let left = offset;
      for (const span of element.childNodes) {
        const length = span.textContent?.length ?? 0;
        if (left <= length && span.firstChild) return set(span.firstChild, left);
        left -= length;
      }
      return set(element, element.childNodes.length);
    };
    place(initialSelection[0], (node, at) => range.setStart(node, at));
    place(initialSelection[1], (node, at) => range.setEnd(node, at));
    selection.removeAllRanges();
    selection.addRange(range);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- on open only
  }, []);

  // Each part in its own style, kept up with the toolbar and the zoom.
  useLayoutEffect(() => {
    ref.current?.querySelectorAll<HTMLElement>('[data-style]').forEach((span) => {
      const { lineHeight: line, fontSize, ...css } = partCss(liveFaceOf(block, Number(span.dataset.style), override, fonts), scale);
      Object.assign(span.style, { ...css, fontSize: `${fontSize}px`, lineHeight: String(line), fontSynthesis: css.fontSynthesis ?? '' });
    });
  }, [block, override, fonts, scale]);

  const read = () => readEditable(ref.current);

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    // Nothing typed here is a workspace shortcut.
    event.stopPropagation();
    const mod = event.ctrlKey || event.metaKey;
    if (event.key === 'Enter' && !event.shiftKey && !mod) {
      event.preventDefault();
      onCommit(read());
      return;
    }
    if (event.key === 'Enter' && event.shiftKey) {
      event.preventDefault();
      document.execCommand('insertText', false, '\n');
      return;
    }
    if (event.key === 'Escape') {
      // Esc closes the editor and KEEPS the edit (Sejda); Undo takes it back.
      event.preventDefault();
      onCommit(read());
      return;
    }
    if (mod && (event.key === 'b' || event.key === 'B')) {
      event.preventDefault();
      onToggle('bold');
      return;
    }
    if (mod && (event.key === 'i' || event.key === 'I')) {
      event.preventDefault();
      onToggle('italic');
    }
  };

  // Keep the pointer's own work (selection by drag, 2x word, 3x line) inside.
  const stop = (event: ReactPointerEvent) => event.stopPropagation();

  /** Drag one handle: the right edge (width) or the ✥ (position). */
  const drag = (kind: 'width' | 'move') => (event: ReactPointerEvent<HTMLSpanElement>) => {
    event.preventDefault();
    event.stopPropagation();
    const target = event.currentTarget;
    target.setPointerCapture(event.pointerId);
    const startX = event.clientX;
    const startY = event.clientY;
    // A hugging frame is dragged as it is drawn (as wide as its text, plus a
    // little slack for the printed face), not as its box up to the page margin.
    const shown = hug && frameRef.current ? frameRef.current.offsetWidth / scale + 2 : box.w;
    const start = { ...box, w: Math.min(box.w, Math.max(8, shown)) };
    const onMove = (move: PointerEvent) => {
      const { x: dx, y: dy } = unrotateVector((move.clientX - startX) / scale, (move.clientY - startY) / scale, turn);
      if (kind === 'width') {
        const w = Math.min(Math.max(8, start.w + dx), pageWidth - start.x);
        onBox({ ...start, w });
      } else {
        const x = Math.min(Math.max(0, start.x + dx), Math.max(0, pageWidth - start.w));
        const y = Math.min(Math.max(0, start.y + dy), Math.max(0, pageHeight - start.h));
        onBox({ ...start, x, y });
      }
    };
    const onUp = () => {
      target.removeEventListener('pointermove', onMove);
      target.removeEventListener('pointerup', onUp);
      target.removeEventListener('pointercancel', onUp);
      ref.current?.focus({ preventScroll: true });
    };
    target.addEventListener('pointermove', onMove);
    target.addEventListener('pointerup', onUp);
    target.addEventListener('pointercancel', onUp);
  };

  useEffect(() => {
    onText(read());
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, the starting text
  }, []);

  const frame: CSSProperties = hug
    ? {
        left: px(box.x),
        top,
        width: 'max-content',
        minWidth: px(Math.min(block.bbox.w, box.w)),
        maxWidth: px(box.w),
        minHeight: px(Math.max(lineHeight, box.h)),
      }
    : {
        left: px(box.x),
        top,
        width: px(box.w),
        minHeight: px(Math.max(lineHeight, box.h)),
      };

  return (
    <div
      ref={frameRef}
      className="tb-editor-frame"
      style={frame}
      data-testid="text-block-editor-frame"
      data-hug={hug ? 'true' : undefined}
      // A press on the border or a handle is the frame's own: never a click on the page.
      onPointerDown={stop}
      onClick={(event) => event.stopPropagation()}
    >
      <div
        ref={ref}
        className="tb-editor"
        data-testid="text-block-editor"
        data-block-id={block.id}
        data-family={style.family}
        data-own-font={face.own ? 'true' : undefined}
        data-size={style.size}
        data-bold={style.bold ? 'true' : 'false'}
        data-italic={style.italic ? 'true' : 'false'}
        data-color={style.color}
        data-x-pt={box.x.toFixed(2)}
        data-baseline-pt={baseline.toFixed(2)}
        data-w-pt={box.w.toFixed(2)}
        role="textbox"
        aria-multiline="true"
        aria-label="Edit the document’s text"
        contentEditable="plaintext-only"
        suppressContentEditableWarning
        spellCheck={false}
        style={{
          ...face.css,
          fontSize: px(face.style.size),
          lineHeight: `${px(lineHeight)}px`,
          color: style.color,
          fontKerning: 'none',
        }}
        onKeyDown={onKeyDown}
        onInput={() => onText(read())}
        onPaste={(event) => {
          event.preventDefault();
          const text = event.clipboardData.getData('text/plain').replace(/\r\n?/g, '\n').normalize('NFC');
          if (text) document.execCommand('insertText', false, text);
        }}
        onDrop={(event) => event.preventDefault()}
        onPointerDown={stop}
        onClick={(event) => event.stopPropagation()}
      />
      <span
        className="tb-editor__width"
        data-testid="text-block-width"
        role="separator"
        aria-label="Drag to change the width of the text box"
        title="Drag to change the width"
        onPointerDown={drag('width')}
      />
      {/* Sejda: the frame's own border drags the text; the grip is a bigger target. */}
      {(['top', 'bottom', 'left'] as const).map((edge) => (
        <span
          key={edge}
          className={`tb-editor__edge tb-editor__edge--${edge}`}
          data-testid={`text-block-edge-${edge}`}
          aria-hidden="true"
          title="Drag to move the text"
          onPointerDown={drag('move')}
        />
      ))}
      <span
        className={`tb-editor__move${moving ? ' is-on' : ''}`}
        data-testid="text-block-move-handle"
        aria-label="Drag to move the text"
        title="Drag to move the text"
        onPointerDown={drag('move')}
      >
        ✥
      </span>
    </div>
  );
}
