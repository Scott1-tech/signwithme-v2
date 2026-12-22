import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { ApiError } from '../../api/client';
import { isTextOp, type Align, type DocumentOp, type FitMode, type Hex } from '../../api/document';
import type { EditorDocument } from '../../hooks/useContractDocument';
import type { PdfViewerState } from '../../hooks/usePdfViewer';
import type { AnnotationStore } from '../../hooks/useAnnotations';
import {
  ANNOTATION_COLOR_HEX,
  MAX_ANNOTATIONS,
  MAX_TEXT_LENGTH,
  clampSize,
  makeAnnotationId,
  makeTextualAnnotation,
  type AnnotationColor,
  type EditGroup,
} from '../../lib/annotations';
import { LIBERATION_OF, isFontFamily } from '../../lib/fonts';
import { measureEditorText } from '../../lib/editorFonts';
import { canonical } from '../../lib/markupWire';
import { checkPrintable, stripIgnorable } from '../../lib/textCheck';
import { mapPointPt, UNROTATED } from '../../lib/viewport';
import type { EditSession } from '../session/useEditSession';
import { newOpId } from '../session/useEditSession';
import { fetchPreview } from './previewFetch';
import { useLiveFit } from './liveFit';
import { TextBlockEditor, type EditorHandle } from './TextBlockEditor';
import { TextBlockLayer, type OverflowNotice, type PendingEdit } from './TextBlockLayer';
import { TextFloatingToolbar } from './TextFloatingToolbar';
import { FloatAbove } from './FloatAbove';
import { NO_FONTS, type PageFonts } from './liveStyle';
import {
  autoBoxFor,
  editOf,
  isAutoBox,
  offsetAt,
  opFor,
  opOfBlock,
  rowAt,
  usesAutoBox,
  withBlockOp,
  wordAt,
  type BoxPt,
  type EditResult,
  type StyleOverride,
} from './textOps';
import { useServerTextModel, type EditableBlock, type TextStyle } from './useServerTextModel';

/**
 * F1b: the whole «edit the PDF's own text» interaction, for the workspace.
 *
 * Owns the open editor, the server previews painted over the pages
 * (`viewer.setPageOverride`), the masks, the overflow notices; the op list
 * itself is the session's (`session.changeOps`: one `'ops'` history step and
 * one autosave per block commit).
 *
 * PREVIEW = EXPORT. What the page shows of an edit is the SERVER's one-page
 * preview (the same engine path as the commit), never a client imitation:
 *  * editor open  → `preview?hide=<block>` (the page without that block's
 *    glyphs, every other op applied), the editor's DOM text over it;
 *  * editor closed → `preview` of the page once the draft revision holding
 *    the edit is saved;
 *  * in between → the new text in the server's face over a mask of the
 *    paper's median colour (`pending`) -- on the screen only, never sent.
 *
 * NOTHING ON THE SERVER UNTIL SOMETHING CHANGES (2026-12-01, fix 5). Clicking
 * a line opens its editor without a draft: the editor then stands on the mask
 * only (a preview needs a draft). The draft is started by the first edit that
 * really changes something (`applyChange`), and the op goes into it.
 */

interface OpenEdit {
  token: number;
  page: number;
  block: EditableBlock;
  opId: string;
  initialText: string;
  initialEdit: EditResult;
  selection: [number, number];
  override: StyleOverride | null;
  box: BoxPt | null;
  userBox: boolean;
  fit: FitMode;
  /** F2: the toolbar's alignment / line spacing for this block (null = as it was). */
  align: Align | null;
  lineHeight: number | null;
  mask: string | null;
  previewReady: boolean;
  moving: boolean;
}

interface Installed {
  digest: string;
  hide: string | null;
}

interface Options {
  inspector: HTMLDivElement | null;
  contractId: string | undefined;
  session: EditSession;
  editor: EditorDocument;
  viewer: PdfViewerState;
  /** Edit text is armed (the layer is shown). */
  armed: boolean;
  pageSizeOf: (page: number | null) => { width: number; height: number } | null;
  store: AnnotationStore;
  selectAnnotation: (id: string | null) => void;
  setNote: (note: string | null) => void;
  /** F2: «Link» on the floating toolbar -- a link over the edited block's box. */
  onLink?: (page: number, pageUid: string, box: { x: number; y: number; w: number; h: number }) => void;
}

const keyOf = (uid: string, blockId: string) => `${uid}|${blockId}`;

function nearestPalette(hex: string): AnnotationColor {
  const parse = (value: string) => [1, 3, 5].map((at) => parseInt(value.slice(at, at + 2), 16));
  const [r, g, b] = parse(hex.length === 7 ? hex : '#000000');
  let best: AnnotationColor = 'black';
  let distance = Infinity;
  (Object.keys(ANNOTATION_COLOR_HEX) as AnnotationColor[]).forEach((name) => {
    const [pr, pg, pb] = parse(ANNOTATION_COLOR_HEX[name]);
    const d = (pr - r) ** 2 + (pg - g) ** 2 + (pb - b) ** 2;
    if (d < distance) {
      distance = d;
      best = name;
    }
  });
  return best;
}

export function useTextEditing({
  inspector,
  contractId,
  session,
  editor,
  viewer,
  armed,
  pageSizeOf,
  store,
  selectAnnotation,
  setNote,
  onLink,
}: Options) {
  const onLinkRef = useRef(onLink);
  onLinkRef.current = onLink;
  /** ROTFIX: the blocks are the engine's -- the page they live on is the UNROTATED one. */
  const { frameOf } = viewer;
  const flatSizeOf = useCallback(
    (page: number) => {
      const frame = frameOf(page);
      return frame ? { width: frame.width, height: frame.height } : pageSizeOf(page);
    },
    [frameOf, pageSizeOf],
  );
  const doc = editor.doc;
  const versionNo = doc?.current_version.version_no ?? null;
  const fileHash = doc?.current_version.file_hash ?? null;
  const models = useServerTextModel(contractId, versionNo, fileHash);
  const requestModel = models.request;
  const available = editor.status === 'ready' && Boolean(doc);
  const editing = session.mode === 'edit';

  const uidOf = useCallback(
    (page: number) => editor.pages.find((entry) => entry.position === page)?.page_uid ?? null,
    [editor.pages],
  );
  const pageOf = useCallback(
    (uid: string) => editor.pages.find((entry) => entry.page_uid === uid)?.position ?? null,
    [editor.pages],
  );

  const [open, setOpenState] = useState<OpenEdit | null>(null);
  const openRef = useRef<OpenEdit | null>(null);
  const setOpen = useCallback((next: OpenEdit | null) => {
    openRef.current = next;
    setOpenState(next);
  }, []);
  const [liveText, setLiveText] = useState('');
  /** The PDF's own fonts of the pages edited so far (this version of the file). */
  const [fontsByPage, setFontsByPage] = useState<ReadonlyMap<number, PageFonts>>(new Map());
  const { pageFontFamilies } = viewer;
  useEffect(() => setFontsByPage(new Map()), [fileHash]);
  const loadFonts = useCallback((page: number) => {
    void pageFontFamilies(page).then((fonts) => {
      if (fonts.size) setFontsByPage((current) => new Map(current).set(page, fonts));
    });
  }, [pageFontFamilies]);
  const handleRef = useRef<EditorHandle | null>(null);
  /** A text being dragged by itself (Sejda): its box when the drag started. */
  const dragRef = useRef<{ blockId: string; start: BoxPt } | null>(null);
  const tokenRef = useRef(0);
  const sessionRef = useRef(session);
  sessionRef.current = session;
  /** Changes waiting for the draft to start, one after another (see `applyChange`). */
  const queueRef = useRef<Promise<boolean>>(Promise.resolve(true));
  const waitingRef = useRef(0);
  /** A change is waiting for the draft to start (shown: «Apply changes» stays live meanwhile). */
  const [applying, setApplying] = useState(false);

  const installedRef = useRef(new Map<string, Installed>());
  const [installedVersion, setInstalledVersion] = useState(0);
  const bumpInstalled = () => setInstalledVersion((value) => value + 1);
  const fetchingRef = useRef(new Map<string, string>());
  const masksRef = useRef(new Map<string, string>());
  const [previewOverflow, setPreviewOverflow] = useState<
    Record<string, Pick<OverflowNotice, 'linesOver' | 'neededH' | 'collision' | 'pageEdge'>>
  >({});

  /* -- the models of the pages on screen ------------------------------------ */

  const active = armed && available;
  useEffect(() => {
    if (!active) return;
    viewer.windowPages.forEach((page) => {
      const uid = uidOf(page);
      if (uid) void requestModel(uid);
    });
  }, [active, viewer.windowPages, uidOf, requestModel]);

  /* -- ops by page ------------------------------------------------------------ */

  const opsByPage = useMemo(() => {
    // F2: every op that belongs to one page (a text edit, a redaction, a
    // removed image, a link) changes that page's preview; page moves do not.
    const map = new Map<string, DocumentOp[]>();
    session.ops.forEach((op) => {
      if (!('page_uid' in op) || op.kind.startsWith('page.')) return;
      const list = map.get(op.page_uid);
      if (list) list.push(op);
      else map.set(op.page_uid, [op]);
    });
    return map;
  }, [session.ops]);
  const digestOf = useCallback((uid: string) => canonical(opsByPage.get(uid) ?? []), [opsByPage]);

  /* -- previews of the closed edits ------------------------------------------ */

  const clearAllOverrides = useCallback(() => {
    installedRef.current.forEach((_value, uid) => {
      const page = pageOf(uid);
      if (page) void viewer.setPageOverride(page, null);
    });
    installedRef.current.clear();
    fetchingRef.current.clear();
    bumpInstalled();
  }, [pageOf, viewer]);

  // The session ended: the pages are the document's again (a commit replaces
  // the whole source anyway; a cancel does not).
  const wasEditing = useRef(editing);
  useEffect(() => {
    if (wasEditing.current && !editing) {
      setOpen(null);
      clearAllOverrides();
      setPreviewOverflow({});
    }
    wasEditing.current = editing;
  }, [editing, clearAllOverrides, setOpen]);

  useEffect(() => {
    if (!editing || !contractId) return;
    const openUid = openRef.current?.block.pageUid ?? null;
    const pages = new Set<string>([...opsByPage.keys(), ...installedRef.current.keys()]);
    pages.forEach((uid) => {
      if (uid === openUid) return;
      const page = pageOf(uid);
      if (!page) return;
      const installed = installedRef.current.get(uid);
      if (!opsByPage.has(uid)) {
        if (installed) {
          installedRef.current.delete(uid);
          void viewer.setPageOverride(page, null).then(() => bumpInstalled());
        }
        return;
      }
      if (session.status !== 'saved') return;
      const want = digestOf(uid);
      if (installed && installed.digest === want && !installed.hide) return;
      const revision = session.revision;
      const ticket = `${want}@${revision}`;
      if (fetchingRef.current.get(uid) === ticket) return;
      fetchingRef.current.set(uid, ticket);
      fetchPreview(contractId, uid, revision)
        .then((bytes) => {
          if (fetchingRef.current.get(uid) !== ticket) return false;
          return viewer.setPageOverride(page, bytes);
        })
        .then((ok) => {
          if (ok && fetchingRef.current.get(uid) === ticket) {
            installedRef.current.set(uid, { digest: want, hide: null });
            fetchingRef.current.delete(uid);
            bumpInstalled();
          }
        })
        .catch((cause: unknown) => {
          fetchingRef.current.delete(uid);
          if (cause instanceof ApiError && cause.code === 'text_overflow') {
            const opId = cause.details.op_id as string | undefined;
            if (opId) {
              setPreviewOverflow((current) => ({
                ...current,
                [opId]: {
                  linesOver: Number(cause.details.lines_over) || 0,
                  neededH: typeof cause.details.needed_h_pt === 'number' ? (cause.details.needed_h_pt as number) : null,
                  collision: cause.details.reason === 'collision',
                  pageEdge: cause.details.reason === 'page_edge',
                },
              }));
            }
          }
        });
    });
    // `installedVersion` re-runs this once an override landed.
  }, [editing, contractId, opsByPage, session.status, session.revision, digestOf, pageOf, viewer, installedVersion, open]);

  // A new op list: the preview-time overflow notices are re-decided by the next preview.
  useEffect(() => {
    setPreviewOverflow({});
  }, [session.ops]);

  /* -- the editor --------------------------------------------------------------- */

  const styleOf = useCallback(
    (edit: OpenEdit): TextStyle => ({ ...edit.block.style, ...(edit.override ?? {}) }) as TextStyle,
    [],
  );

  /** The editor chooses the box itself: the user set none, and the fit / alignment allow it. */
  const isAuto = useCallback(
    (edit: OpenEdit): boolean =>
      !edit.userBox && usesAutoBox(edit.fit, edit.align) && flatSizeOf(edit.page) !== null,
    [flatSizeOf],
  );

  /**
   * The box a commit sends: the user's; else (fix 1, Sejda's way) the block's
   * own place widened to the page's right margin, so added words extend the
   * line to the right and wrap only at the margin; `preserve` keeps the
   * block's own box, `wrap` grows it to fit one row of text.
   */
  const boxFor = useCallback(
    (edit: OpenEdit, text: string): BoxPt | null => {
      if (edit.userBox || edit.fit === 'preserve') return edit.box;
      const block = edit.block;
      if (usesAutoBox(edit.fit, edit.align)) {
        const page = flatSizeOf(edit.page);
        return page ? autoBoxFor(block, page.width) : edit.box;
      }
      if (edit.fit === 'shrink' || edit.fit === 'overflow') return edit.box;
      if (text === stripIgnorable(block.text.normalize('NFC')) && !edit.override) return edit.box;
      if (text.includes('\n') || block.rows.length > 1) return edit.box;
      const style = styleOf(edit);
      const width = measureEditorText(text, style.family, style.bold, style.italic, style.size);
      if (width <= block.bbox.w - 0.5) return edit.box;
      const pageWidth = flatSizeOf(edit.page)?.width ?? block.bbox.x + width + 2;
      return { ...block.bbox, w: Math.min(width + 1, Math.max(block.bbox.w, pageWidth - block.bbox.x - 1)) };
    },
    [flatSizeOf, styleOf],
  );

  const operationFor = useCallback((current: OpenEdit, value: string) => {
    const edit = {
      text: value, override: current.override, fit: current.fit, align: current.align, lineHeight: current.lineHeight,
    };
    // Nothing typed, restyled or laid out anew: no op, whatever box the editor would send with one.
    if (!current.userBox && opFor(current.opId, current.block, { ...edit, box: null }) === null) return null;
    return opFor(current.opId, current.block, { ...edit, box: boxFor(current, value) });
  }, [boxFor]);
  const liveOp = useMemo(() => open ? operationFor(open, liveText) : null, [open, liveText, operationFor]);
  const fitCheck = useLiveFit(contractId, versionNo, liveOp);

  /**
   * One user change of the op list. Fix 5: the draft is started HERE, by the
   * first change that is real -- not by opening the page or clicking a line.
   * With a draft already open (and nothing waiting) the change is applied at
   * once, as before. Otherwise the changes wait for the draft, in the order
   * they were made; one that could not be kept (the draft did not start: the
   * reason is on screen) says so.
   */
  const applyChange = useCallback(
    (label: string, update: (list: DocumentOp[]) => DocumentOp[]): Promise<boolean> => {
      if (waitingRef.current === 0 && sessionRef.current.mode === 'edit') {
        sessionRef.current.changeOps(label, update);
        void sessionRef.current.flush();
        return Promise.resolve(true);
      }
      waitingRef.current += 1;
      setApplying(true);
      const run = async (): Promise<boolean> => {
        try {
          const started = await sessionRef.current.ensureEditing();
          if (!started) {
            setNote('That edit was not kept: editing could not start (see the message above). Try again.');
            return false;
          }
          sessionRef.current.changeOps(label, update);
          // After the render that makes the autosave active: send it now, not after the debounce.
          window.setTimeout(() => void sessionRef.current.flush(), 0);
          return true;
        } finally {
          waitingRef.current -= 1;
          if (waitingRef.current === 0) setApplying(false);
        }
      };
      const next = queueRef.current.then(run, run);
      queueRef.current = next;
      return next;
    },
    [setNote],
  );
  /** Resolves when every change made so far is in the draft (or was refused). */
  const whenApplied = useCallback((): Promise<boolean> => queueRef.current, []);

  const commitOpen = useCallback(
    (text?: string): boolean => {
      const current = openRef.current;
      if (!current) return true;
      // Zero-width format characters (U+200B ... -- a pasted Docusign line
      // carries them) are not printed: left out, never a refusal.
      const value = stripIgnorable((text ?? handleRef.current?.read() ?? current.initialText).normalize('NFC'));
      const initial = current.initialEdit;
      if (value === stripIgnorable(initial.text.normalize('NFC')) && current.override === initial.override
        && current.box === initial.box && current.fit === initial.fit && current.align === (initial.align ?? null)
        && current.lineHeight === (initial.lineHeight ?? null)) {
        setOpen(null);
        setNote(null);
        return true;
      }
      const style = styleOf(current);
      const op = operationFor(current, value);
      // The Liberation faces are checked here; a B2 family by the server (422 `undrawable_character`).
      const refusal =
        op?.kind === 'text.replace' && isFontFamily(style.family)
          ? checkPrintable(value.replace(/\n/g, ' '), style.family, style.bold, style.italic)
          : null;
      if (refusal) {
        setNote(refusal);
        handleRef.current?.focus();
        return false;
      }
      const key = { pageUid: current.block.pageUid, blockId: current.block.id };
      setOpen(null);
      setNote(null);
      void applyChange(op?.kind === 'text.delete' ? 'Delete text' : 'Edit text', (list) => withBlockOp(list, key, op));
      return true;
    },
    [applyChange, operationFor, setNote, setOpen, styleOf],
  );

  const openBlock = useCallback(
    (page: number, block: EditableBlock, point: { x: number; y: number } | null, clicks: number) => {
      if (!contractId || !block.editable) return;
      if (openRef.current && !commitOpen()) return;
      const key = { pageUid: block.pageUid, blockId: block.id };
      const op = opOfBlock(session.opsRef.current, key);
      const saved = editOf(block, op);
      // A box the editor chose itself (widened to the margin) is not a box set by hand.
      const pageSize = flatSizeOf(page);
      const auto = Boolean(saved.box && pageSize && usesAutoBox(saved.fit, saved.align) && isAutoBox(block, saved.box, pageSize.width));
      const edit: EditResult = auto ? { ...saved, box: null } : saved;
      const text = edit.text;
      const offset = op || !point ? text.length : Math.min(text.length, offsetAt(block, point.x, point.y));
      const selection: [number, number] =
        clicks >= 3 ? rowAt(text, offset) : clicks === 2 ? wordAt(text, offset) : [offset, offset];
      const maskKey = keyOf(block.pageUid, block.id);
      const inDraft = sessionRef.current.mode === 'edit';
      // Without a draft there is no preview to hide the block's own glyphs:
      // the mask does it alone, so it is never left out (white when the
      // paper's colour cannot be read).
      const sampled = viewer.overriddenPages.has(page)
        ? null
        : viewer.sampleColor(page, block.bbox) ?? (inDraft ? null : '#ffffff');
      if (sampled) masksRef.current.set(maskKey, sampled);
      tokenRef.current += 1;
      const token = tokenRef.current;
      setLiveText(text);
      loadFonts(page);
      setOpen({
        token,
        page,
        block,
        opId: op?.id ?? newOpId(),
        initialText: text,
        initialEdit: edit,
        selection,
        override: edit.override,
        box: edit.box,
        userBox: Boolean(edit.box),
        fit: edit.fit,
        align: edit.align ?? null,
        lineHeight: edit.lineHeight ?? null,
        mask: masksRef.current.get(maskKey) ?? sampled,
        previewReady: false,
        moving: false,
      });
      // Fix 5: no draft yet -- nothing is asked of the server; the first real
      // change starts it (`applyChange`).
      if (!inDraft) return;
      // The page without this block, every other edit applied.
      void session
        .flush()
        .then(() => fetchPreview(contractId, block.pageUid, session.revisionRef.current, block.id))
        .then((bytes) => (openRef.current?.token === token ? viewer.setPageOverride(page, bytes) : false))
        .then((ok) => {
          if (!ok || openRef.current?.token !== token) return;
          installedRef.current.set(block.pageUid, { digest: 'hide', hide: block.id });
          bumpInstalled();
          const current = openRef.current;
          if (current) setOpen({ ...current, previewReady: true });
        })
        .catch(() => {
          /* the mask stays: the editor still works over it */
        });
    },
    [commitOpen, contractId, flatSizeOf, loadFonts, session, setOpen, viewer],
  );

  // A press anywhere outside the editor and its toolbar is «done».
  useEffect(() => {
    if (!open) return undefined;
    const onDown = (event: PointerEvent) => {
      const target = event.target as Element | null;
      if (!target || typeof target.closest !== 'function') return;
      if (target.closest('.tb-editor-frame, .tb-toolbar, .tb-block, .tb-overflow__panel')) return;
      // «Apply changes» commits the open editor itself, then saves. Committing
      // here, on the press, would re-render that button (disabled while the
      // draft starts) before its click, and the click would be lost.
      if (target.closest('[data-testid="editor-save"]')) return;
      commitOpen();
    };
    document.addEventListener('pointerdown', onDown, true);
    return () => document.removeEventListener('pointerdown', onDown, true);
  }, [open, commitOpen]);

  // Leaving the tool closes the editor (committing it). The END of a session
  // closes it too (the effect above); having no session yet does not -- an
  // editor may be open before the draft exists (fix 5).
  useEffect(() => {
    if (!armed && openRef.current) commitOpen();
  }, [armed, commitOpen]);

  const changeStyle = useCallback(
    (change: StyleOverride) => {
      const current = openRef.current;
      if (!current) return;
      setOpen({ ...current, override: { ...(current.override ?? {}), ...change } });
      // The caret goes back to the text -- unless the user is typing in the size box.
      window.setTimeout(() => {
        const active = document.activeElement as HTMLElement | null;
        if (active?.closest('.tb-toolbar') && active.tagName === 'INPUT') return;
        handleRef.current?.focus();
      }, 0);
    },
    [setOpen],
  );

  const deleteOpen = useCallback(() => {
    const current = openRef.current;
    if (!current) return;
    commitOpen('');
  }, [commitOpen]);

  const duplicateOpen = useCallback(() => {
    const current = openRef.current;
    if (!current) return;
    const value = handleRef.current?.read() ?? current.initialText;
    const style = styleOf(current);
    const box = boxFor(current, value) ?? current.block.bbox;
    if (!commitOpen(value)) return;
    if (store.items.length >= MAX_ANNOTATIONS) {
      setNote(`This contract already has the maximum of ${MAX_ANNOTATIONS} annotations.`);
      return;
    }
    const text = value.split('\n')[0].slice(0, MAX_TEXT_LENGTH).trim();
    if (!text) return;
    const size = clampSize(style.size, 'text');
    const baseline = current.block.firstBaseline + (box.y - current.block.bbox.y);
    const id = makeAnnotationId(store.items.map((item) => item.id));
    const color = nearestPalette(style.color);
    // ROTFIX: the block is the engine's (unrotated); a text annotation is on the page as displayed.
    const frame = frameOf(current.page);
    const flatAt = { x: box.x + 8, y: Math.min((flatSizeOf(current.page)?.height ?? baseline + 40) - 2, baseline + size * 1.6) };
    const at = frame && frame.rotation !== 0 ? mapPointPt(flatAt, frame, UNROTATED, frame.rotation) : flatAt;
    store.add(
      makeTextualAnnotation('text', {
        id,
        page: current.page,
        x_pt: at.x,
        y_pt: at.y,
        text,
        font: isFontFamily(style.family) ? LIBERATION_OF[style.family] : 'LiberationSans',
        size_pt: size,
        color: color === 'black' ? undefined : color,
        bold: style.bold,
        italic: style.italic,
      }),
    );
    selectAnnotation(id);
    setNote('Duplicated as a new text annotation, selected below the original (it is markup, not part of the page’s text).');
  }, [boxFor, commitOpen, flatSizeOf, frameOf, selectAnnotation, setNote, store, styleOf]);

  const fitOp = useCallback(
    (opId: string, fit: FitMode) => {
      void applyChange(fit === 'shrink' ? 'Shrink text to fit' : 'Allow text overlap', (list) =>
        list.map((op) => (op.id === opId && op.kind === 'text.replace' ? { ...op, fit } : op)),
      );
    },
    [applyChange],
  );

  /* -- «Convert to real edit» (a legacy WE group) ------------------------------ */

  const convertGroup = useCallback(
    async (group: EditGroup): Promise<boolean> => {
      if (!group.text) return false;
      const uid = uidOf(group.whiteout.page);
      if (!uid || !contractId) return false;
      if (!(await sessionRef.current.ensureEditing())) return false;
      const model = await models.request(uid);
      if (!model) {
        setNote('The page’s text could not be read; nothing was converted.');
        return false;
      }
      const w = group.whiteout;
      const overlap = (block: EditableBlock) => {
        const x = Math.max(0, Math.min(block.bbox.x + block.bbox.w, w.x_pt + w.w_pt) - Math.max(block.bbox.x, w.x_pt));
        const y = Math.max(0, Math.min(block.bbox.y + block.bbox.h, w.y_pt + w.h_pt) - Math.max(block.bbox.y, w.y_pt));
        return x * y;
      };
      const block = [...model.blocks].filter((item) => item.editable).sort((a, b) => overlap(b) - overlap(a))[0];
      if (!block || overlap(block) <= 0) {
        setNote('No editable text of the page is under this edit; it stays as it is.');
        return false;
      }
      const text = group.text;
      const colorHex = (text.color ? ANNOTATION_COLOR_HEX[text.color] : '#000000') as Hex;
      const op = opFor(opOfBlock(session.opsRef.current, { pageUid: uid, blockId: block.id })?.id ?? newOpId(), block, {
        text: text.text,
        override: {
          family: LIBERATION_OF[text.font],
          size: text.size_pt,
          color: colorHex,
          bold: Boolean(text.bold),
          italic: Boolean(text.italic),
        },
        box: null,
        fit: 'wrap',
      });
      session.changeOps('Convert to real edit', (list) => withBlockOp(list, { pageUid: uid, blockId: block.id }, op));
      store.remove(text.id, 'Convert to real edit');
      void session.flush();
      setNote('Converted: the line is now edited in the document itself (the white box is gone). Save changes to keep it.');
      return true;
    },
    [contractId, models, session, setNote, store, uidOf],
  );

  /* -- what the page draws -------------------------------------------------------- */

  /** Blocks whose op puts them somewhere else: x/y of their new place. */
  const movedOf = (pageOps: DocumentOp[]) => {
    const map = new Map<string, { x: number; y: number }>();
    pageOps.forEach((op) => {
      if (op.kind !== 'text.replace' || !op.box) return;
      const from = op.target.bbox;
      if (Math.abs(op.box.x_pt - from.x_pt) > 0.5 || Math.abs(op.box.y_pt - from.y_pt) > 0.5) {
        map.set(op.target.block_id, { x: op.box.x_pt, y: op.box.y_pt });
      }
    });
    return map;
  };

  const overflowByOp = useMemo(() => {
    const map = new Map<string, Pick<OverflowNotice, 'linesOver' | 'neededH' | 'collision' | 'pageEdge'>>();
    session.warnings.forEach((warning) => {
      if (warning.code !== 'text_overflow' || typeof warning.op_id !== 'string') return;
      const op = session.ops.find((item) => item.id === warning.op_id);
      if (op?.kind === 'text.replace' && op.fit === 'overflow' && warning.reason !== 'page_edge') return;
      map.set(warning.op_id, {
        linesOver: Number(warning.lines_over) || 0,
        neededH: typeof warning.needed_h_pt === 'number' ? (warning.needed_h_pt as number) : null,
        collision: warning.reason === 'collision' || (Number(warning.collisions) || 0) > 0,
        pageEdge: warning.reason === 'page_edge',
      });
    });
    Object.entries(previewOverflow).forEach(([opId, value]) => map.set(opId, value));
    return map;
  }, [previewOverflow, session.ops, session.warnings]);

  const renderLayer = useCallback(
    (page: number): ReactNode => {
      const uid = uidOf(page);
      if (!uid) return null;
      const model = models.models.get(uid) ?? null;
      const pageOps = opsByPage.get(uid) ?? [];
      const installed = installedRef.current.get(uid);
      const current = open && open.page === page ? open : null;
      const upToDate = installed && !installed.hide && installed.digest === digestOf(uid);
      const pending: PendingEdit[] = [];
      const overflow: OverflowNotice[] = [];
      if (model) {
        const byId = new Map(model.blocks.map((block) => [block.id, block]));
        pageOps.forEach((op) => {
          if (!isTextOp(op)) return;
          const block = byId.get(op.target.block_id);
          if (!block || block.id === current?.block.id) return;
          const edit = editOf(block, op);
          if (!upToDate) pending.push({ block, edit, mask: masksRef.current.get(keyOf(uid, block.id)) ?? null });
          const notice = overflowByOp.get(op.id);
          if (notice && op.kind === 'text.replace') {
            overflow.push({ opId: op.id, block, box: edit.box ?? block.bbox, fit: edit.fit, ...notice });
          }
        });
        // A block the override hides but no op or editor shows: its own text, until the page is refreshed.
        if (installed?.hide && installed.hide !== current?.block.id && !pageOps.some((op) => isTextOp(op) && op.target.block_id === installed.hide)) {
          const block = byId.get(installed.hide);
          if (block) pending.push({ block, edit: editOf(block, undefined), mask: null });
        }
      }
      let editorNode: ReactNode = null;
      let openMask: { box: BoxPt; color: string } | null = null;
      if (current) {
        const style = styleOf(current);
        const box = boxFor(current, liveText) ?? current.box ?? current.block.bbox;
        const size = flatSizeOf(page) ?? { width: model?.width ?? 612, height: model?.height ?? 792 };
        if (!current.previewReady && current.mask) openMask = { box: current.block.bbox, color: current.mask };
        const scale = viewer.scale;
        editorNode = (
          <>
            <div className={fitCheck?.blocked ? 'text-fit-boundary' : undefined} style={{ display: 'contents' }}>
            <TextBlockEditor
              key={current.token}
              block={current.block}
              scale={scale}
              turn={frameOf(page)?.rotation ?? 0}
              initialText={current.initialText}
              initialSelection={current.selection}
              style={style}
              override={current.override}
              fonts={fontsByPage.get(page) ?? NO_FONTS}
              box={box}
              hug={isAuto(current)}
              moving={current.moving}
              pageWidth={size.width}
              pageHeight={size.height}
              onText={setLiveText}
              onCommit={(text) => void commitOpen(text)}
              onToggle={(which) => changeStyle({ [which]: !style[which] })}
              onBox={(next) => {
                const latest = openRef.current;
                if (latest) setOpen({ ...latest, box: next, userBox: true });
              }}
              handleRef={handleRef}
            />
            </div>
            {<FloatAbove anchor='[data-testid="text-block-editor-frame"]' testId="text-toolbar-float"><TextFloatingToolbar
              feedback={fitCheck}
              fit={current.fit}
              onFit={(fit) => {
                const latest = openRef.current;
                if (latest) setOpen({ ...latest, fit });
              }}
              onAccept={() => { commitOpen(); }}
              style={style}
              originalFont={current.block.originalFont}
              substitute={current.block.style.family}
              onStyle={changeStyle}
              onDuplicate={duplicateOpen}
              onDelete={deleteOpen}
              onDone={() => window.setTimeout(() => handleRef.current?.focus(), 0)}
              align={current.align ?? 'left'}
              lineHeight={current.lineHeight}
              onAlign={(align) => {
                const latest = openRef.current;
                if (latest) setOpen({ ...latest, align });
              }}
              onLineHeight={(lineHeight) => {
                const latest = openRef.current;
                if (latest) setOpen({ ...latest, lineHeight });
              }}
              onLink={
                onLinkRef.current
                  ? () => {
                      const latest = openRef.current;
                      if (!latest) return;
                      const at = boxFor(latest, liveText) ?? latest.box ?? latest.block.bbox;
                      onLinkRef.current?.(latest.page, latest.block.pageUid, at);
                    }
                  : undefined
              }
            /></FloatAbove>}
          </>
        );
      }
      return (
        <TextBlockLayer
          pageNumber={page}
          scale={viewer.scale}
          frame={frameOf(page)}
          model={model}
          error={models.errors.get(uid) ?? null}
          onRetry={() => void requestModel(uid)}
          editedBlocks={new Set(pageOps.filter(isTextOp).map((op) => op.target.block_id))}
          movedTo={movedOf(pageOps)}
          openBlockId={current?.block.id ?? null}
          pending={pending}
          fonts={fontsByPage.get(page)}
          overflow={overflow}
          openMask={openMask}
          onOpen={(block, point, clicks) => {
            if (!editing) {
              // Fix 5: a click on the text only opens its editor. The draft
              // starts when something is really changed -- when allowed.
              if (session.capabilities && !session.capabilities.can_edit) {
                setNote('This document cannot be edited by you now (see the reason next to «Edit PDF»).');
                return;
              }
              if (session.lock) {
                setNote('Someone else is editing this document now (see the message above).');
                return;
              }
              if (session.recovery) {
                setNote('Resume or discard your earlier draft first (see the message above).');
                return;
              }
            }
            openBlock(page, block, point, clicks);
          }}
          onFit={fitOp}
          onKeepEditing={(block) => openBlock(page, block, null, 1)}
          onDrag={(block, dx, dy, phase) => {
            if (phase === 'start') {
              if (!editing && (session.lock || session.recovery || (session.capabilities && !session.capabilities.can_edit))) {
                dragRef.current = null;
                return;
              }
              if (openRef.current?.block.id !== block.id) openBlock(page, block, null, 1);
              const latest = openRef.current;
              if (!latest || latest.block.id !== block.id) {
                dragRef.current = null;
                return;
              }
              dragRef.current = { blockId: block.id, start: latest.box ?? latest.block.bbox };
              return;
            }
            const drag = dragRef.current;
            const latest = openRef.current;
            if (!drag || !latest || latest.block.id !== drag.blockId) return;
            const size = flatSizeOf(page) ?? { width: model?.width ?? 612, height: model?.height ?? 792 };
            const start = drag.start;
            const x = Math.min(Math.max(0, start.x + dx), Math.max(0, size.width - start.w));
            const y = Math.min(Math.max(0, start.y + dy), Math.max(0, size.height - start.h));
            setOpen({ ...latest, box: { ...start, x, y }, userBox: true });
            if (phase === 'end') {
              dragRef.current = null;
              window.setTimeout(() => handleRef.current?.focus(), 0);
            }
          }}
        >
          {editorNode}
        </TextBlockLayer>
      );
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `installedVersion` says the overrides moved
    [
      boxFor, changeStyle, commitOpen, deleteOpen, digestOf, duplicateOpen, editing, fitCheck, fitOp, inspector, isAuto, liveText,
      fontsByPage, models.errors, models.models, requestModel, open, openBlock, opsByPage, overflowByOp, flatSizeOf, frameOf, setNote, setOpen,
      styleOf, uidOf, viewer.scale, installedVersion, session,
    ],
  );

  return {
    available,
    renderLayer,
    open,
    applying,
    commitOpen,
    whenApplied,
    convertGroup,
    uidOf,
    pageOf,
    models,
  };
}

export type TextEditing = ReturnType<typeof useTextEditing>;
