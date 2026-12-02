import { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { documentApi, isTextOp, type DocumentOp, type PageOut } from '../../api/document';
import { stripIgnorable } from '../../lib/textCheck';
import { newOpId, type EditSession } from '../session/useEditSession';
import { fitMessage } from './liveFit';
import { adaptModel, type PageTextModel } from './useServerTextModel';
import { matchKey, occurrences, replacementPlan, type FoundLine } from './replaceText';

interface Props {
  contract: string;
  version: number;
  pages: PageOut[];
  order: readonly string[];
  cache: ReadonlyMap<string, PageTextModel>;
  session: EditSession;
  onClose: () => void;
  onApplied: (count: number) => void;
}

const perPage = 25;

export function FindReplace({ contract, version, pages, order, cache, session, onClose, onApplied }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const job = useRef<AbortController | null>(null);
  const snapshot = useRef<DocumentOp[] | null>(null);
  const [find, setFind] = useState('');
  const [replacement, setReplacement] = useState('');
  const [lines, setLines] = useState<FoundLine[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [searched, setSearched] = useState(false);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState('');
  const [error, setError] = useState('');
  const [pageIndex, setPageIndex] = useState(0);
  const [checked, setChecked] = useState<DocumentOp[] | null>(null);
  const [notes, setNotes] = useState<string[]>([]);
  const needle = find.normalize('NFC');
  const value = stripIgnorable(replacement.normalize('NFC'));
  const matches = useMemo(() => lines.flatMap(line => line.starts.map(at => ({ line, at, key: matchKey(line, at) }))), [lines]);
  const visible = matches.slice(pageIndex * perPage, (pageIndex + 1) * perPage);

  useEffect(() => {
    const node = dialog.current;
    node?.showModal();
    node?.querySelector<HTMLInputElement>('input')?.focus();
    return () => { job.current?.abort(); node?.close(); };
  }, []);

  function clearCheck() { setChecked(null); setNotes([]); setError(''); }
  function begin() {
    job.current?.abort();
    const controller = new AbortController();
    job.current = controller;
    setBusy(true);
    clearCheck();
    return controller.signal;
  }

  async function search() {
    if (!needle || busy) return;
    const signal = begin();
    const baseOps = session.opsRef.current;
    const edits = new Map(baseOps.filter(isTextOp).map(op => [`${op.page_uid}:${op.target.block_id}`, op]));
    snapshot.current = baseOps;
    setSearched(false); setLines([]); setSelected(new Set()); setPageIndex(0);
    const byUid = new Map(pages.map(page => [page.page_uid, page]));
    let completed = 0;
    let scans = 0;
    let nextPage = 0;
    const found: FoundLine[] = [];
    async function readPages() {
      while (!signal.aborted && nextPage < order.length) {
        const position = nextPage++;
        const uid = order[position];
        const base = byUid.get(uid);
        if (base?.scanned) scans++;
        else if (base) {
          const model = cache.get(uid) ?? adaptModel(await documentApi.pageText(contract, version, uid, signal));
          for (const block of model.blocks) {
            if (!block.editable) continue;
            const op = edits.get(`${uid}:${block.id}`);
            const text = op?.kind === 'text.delete' ? '' : op ? op.runs.map(run => run.text).join('') : block.text;
            const starts = occurrences(text, needle);
            if (starts.length) found.push({ page: position + 1, block, text, starts });
          }
        }
        if (!signal.aborted) setProgress(`Searched ${++completed} of ${order.length} pages.`);
      }
    }
    try {
      await Promise.all([readPages(), readPages()]);
      if (signal.aborted) return;
      found.sort((a, b) => a.page - b.page);
      setLines(found);
      setSelected(new Set(found.flatMap(line => line.starts.map(at => matchKey(line, at)))));
      setSearched(true);
      setProgress(scans ? `${scans} scanned ${scans === 1 ? 'page has' : 'pages have'} no editable text.` : '');
    } catch {
      if (!signal.aborted) { job.current?.abort(); setError('Could not search every page. Retry the search.'); setProgress(''); }
    } finally { if (job.current?.signal === signal) setBusy(false); }
  }

  async function check() {
    if (!selected.size || busy || !snapshot.current) return;
    if (session.opsRef.current !== snapshot.current) { setError('The draft changed. Find matches again.'); return; }
    const signal = begin();
    const warnings: string[] = [];
    try {
      const { after, pages: touched } = replacementPlan(snapshot.current, lines, selected, needle, value, newOpId);
      const blocks: string[] = [];
      for (const [uid, page] of touched) {
        const ops = after.filter(isTextOp).filter(op => op.page_uid === uid);
        if (!ops.length) continue;
        setProgress(`Checking page ${page}…`);
        const result = await documentApi.checkTextFit(contract, version, uid, ops, signal);
        if (signal.aborted) return;
        if (!result.fits) blocks.push(`Page ${page}: ${fitMessage(result)}`);
        else if (result.font === 'editor' || result.font === 'mixed') warnings.push(`Page ${page} uses an editor font for new characters.`);
      }
      if (blocks.length) {
        setNotes(blocks);
        setError('Some edits need attention. Shorten the replacement or deselect the affected matches.');
      } else {
        setNotes(warnings);
        setChecked(after);
      }
    } catch (cause) {
      if (!signal.aborted) setError(cause instanceof Error ? cause.message : 'Could not check the replacements.');
    } finally {
      if (!signal.aborted) { setBusy(false); setProgress(''); }
    }
  }

  async function apply() {
    const stale = () => { clearCheck(); setError('The draft changed. Find matches again.'); };
    if (!checked || !snapshot.current) { stale(); return; }
    if (session.mode !== 'edit') {
      // Fix 5: no draft yet -- these replacements are the first real change,
      // so they start it. (A draft that comes back with edits is not ours to
      // overwrite: search again.)
      if (snapshot.current.length > 0) { stale(); return; }
      setBusy(true);
      const started = await session.ensureEditing();
      setBusy(false);
      if (!started) { setError('Editing could not start. Close this window to see why, then try again.'); return; }
      if (session.opsRef.current.length > 0) { stale(); return; }
    } else if (session.opsRef.current !== snapshot.current) { stale(); return; }
    session.changeOps('Replace selected text', () => checked);
    void session.flush();
    onApplied(selected.size);
  }

  return createPortal(<dialog ref={dialog} className="replace-dialog" aria-labelledby="replace-heading"
    onCancel={event => { event.preventDefault(); onClose(); }}>
    <div className="replace-heading"><h2 id="replace-heading">Find and replace</h2>
      <button type="button" className="sj-btn" onClick={onClose}>Close</button></div>
    <form onSubmit={event => { event.preventDefault(); void search(); }}>
      <label>Find exact text<input autoFocus required disabled={busy} value={find} onChange={e => {
        setFind(e.target.value); setSearched(false); setLines([]); setSelected(new Set()); setProgress(''); clearCheck();
      }} /></label>
      <label>Replace with<input disabled={busy} value={replacement} onChange={e => { setReplacement(e.target.value); clearCheck(); }} /></label>
      <button type="submit" className="sj-btn" disabled={!needle || busy}>Find matches</button>
    </form>
    <div role="status">{progress || (searched ? `${matches.length} ${matches.length === 1 ? 'match' : 'matches'} in editable text.` : '')}</div>
    {error && <p role="alert" className="replace-error">{error}</p>}
    {matches.length > 0 && <><div className="replace-actions"><strong>{selected.size} selected</strong>
      <button className="sj-btn" disabled={busy} onClick={() => {
        setSelected(selected.size === matches.length ? new Set() : new Set(matches.map(m => m.key))); clearCheck();
      }}>{selected.size === matches.length ? 'Clear selection' : 'Select all'}</button></div>
      <div className="replace-results">{visible.map(({line, at, key}) => <label key={key}>
        <input type="checkbox" disabled={busy} checked={selected.has(key)} onChange={() => {
          const next = new Set(selected); if (!next.delete(key)) next.add(key); setSelected(next); clearCheck();
        }}/>
        <span><small>Page {line.page}</small>{at > 35 ? '…' : ''}{line.text.slice(Math.max(0, at-35), at)}
          <mark>{line.text.slice(at, at + needle.length)}</mark>{line.text.slice(at + needle.length, at + needle.length + 35)}
          {line.text.length > at + needle.length + 35 ? '…' : ''}</span></label>)}</div>
      {matches.length > perPage && <div className="replace-actions"><button className="sj-btn" disabled={!pageIndex} onClick={() => setPageIndex(pageIndex-1)}>Previous matches</button>
        <span>{pageIndex+1} / {Math.ceil(matches.length/perPage)}</span>
        <button className="sj-btn" disabled={(pageIndex+1)*perPage >= matches.length} onClick={() => setPageIndex(pageIndex+1)}>Next matches</button></div>}
      {selected.size > 0 && <p className="replace-summary">{value ? <>Replace <b>{needle}</b> with <b>{value}</b></> : <>Remove the selected occurrences of <b>{needle}</b></>}.</p>}
    </>}
    {notes.length > 0 && <ul className="replace-notes">{notes.map(note => <li key={note}>{note}</li>)}</ul>}
    {checked && <p role="status">The selected changes fit. You can undo them together.</p>}
    {searched && matches.length > 0 && <button type="button" className="sj-btn sj-btn--primary"
      disabled={busy || !selected.size || value === needle} onClick={checked ? () => void apply() : () => void check()}>
      {checked ? 'Add replacements to draft' : 'Check replacements'}</button>}
  </dialog>, document.body);
}
