import { useEffect, useMemo, useRef, useState, type DragEvent } from 'react';
import { Link } from 'react-router-dom';
import { autoSignApi } from '../api/autoSign';
import { templatesApi } from '../api/templates';
import { userSignaturesApi } from '../api/userSignatures';
import { useAutoSignBatch, type Item } from '../hooks/useAutoSignBatch';
import { isInitialsLabel } from '../lib/initials';
import type { UserSignature } from '../types/contract';
import type { Template } from '../types/template';
import '../styles/auto-sign.css';

type Group = 'ask' | 'ready' | 'working' | 'signed';

const groupOf = (item: Item): Group => {
  if (item.step !== 'stored') return item.step === 'working' ? 'working' : 'ask';
  if (!item.row || item.row.state === 'checking') return 'working';
  if (item.row.state === 'signed') return 'signed';
  if (item.problem && !item.signing) return 'ask';
  return item.row.state === 'ready' ? 'ready' : 'ask';
};

const TITLES: Array<[Group, string]> = [
  ['ask', 'Needs you'], ['ready', 'Ready to sign'], ['working', 'Checking'], ['signed', 'Signed'],
];

const count = (n: number, one: string) => `${n} ${one}${n === 1 ? '' : 's'}`;

export function AutoSign() {
  const batch = useAutoSignBatch();
  const [templates, setTemplates] = useState<Template[] | null>(null);
  const [signatures, setSignatures] = useState<UserSignature[] | null>(null);
  const [signatureId, setSignatureId] = useState('');
  const [image, setImage] = useState<string | null>(null);
  const [date, setDate] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    const failed = (cause: unknown) => setError(cause instanceof Error ? cause.message : 'Could not load this page');
    templatesApi.list().then((all) => setTemplates(all.filter((t) => t.status === 'ready'))).catch(failed);
    userSignaturesApi
      .list()
      .then((all) => {
        const usable = all.filter((entry) => !isInitialsLabel(entry.label));
        setSignatures(usable);
        setSignatureId((usable.find((entry) => entry.is_default) ?? usable[0])?.id ?? '');
      })
      .catch(failed);
  }, []);

  useEffect(() => {
    setImage(null);
    if (!signatureId) return undefined;
    let cancelled = false;
    userSignaturesApi.imageAsDataUrl(signatureId).then((url) => !cancelled && setImage(url)).catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [signatureId]);

  const groups = useMemo(() => {
    const out: Record<Group, Item[]> = { ask: [], ready: [], working: [], signed: [] };
    batch.items.forEach((item) => out[groupOf(item)].push(item));
    return out;
  }, [batch.items]);

  const datesNeeded = groups.ready.some((item) => (item.row?.dates ?? 0) > 0);
  const busy = batch.signing !== null;

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      const blob = await autoSignApi.download(
        groups.signed.map((item) => ({ contract_id: item.contractId!, name: item.row?.name ?? item.fileName })),
      );
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = 'signed-contracts.zip';
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'The download failed');
    } finally {
      setSaving(false);
    }
  };

  const drop = (picked: File[]) => {
    setError(null);
    const left = batch.add(picked);
    if (left > 0) setError(`This list holds 200 contracts. ${count(left, 'file')} not added.`);
  };

  if (templates && templates.length === 0) {
    return (
      <section className="page">
        <header className="page__header"><h1>Auto sign</h1></header>
        <p className="empty">There are no templates yet. <Link to="/templates">Add the blank contract as a template</Link> first.</p>
      </section>
    );
  }

  return (
    <section className="page autosign">
      <header className="page__header"><h1>Auto sign</h1></header>
      <Drop disabled={busy || !templates} first={batch.items.length === 0} onFiles={drop} />
      {error && <p className="alert alert--error" role="alert">{error}</p>}
      {batch.offline && <p className="alert alert--warn">The server is not answering. Trying again…</p>}

      {(groups.ready.length > 0 || busy) && (
        <div className="card autosign__bar">
          {signatures && signatures.length === 0 ? (
            <p><Link to="/signatures">Save your signature</Link> first, then come back here.</p>
          ) : (
            <>
              <div className="autosign__signature">
                {image ? <img src={image} alt="Your signature" /> : <span className="hint">Loading…</span>}
                {signatures && signatures.length > 1 && (
                  <select aria-label="Signature" value={signatureId} disabled={busy} onChange={(event) => setSignatureId(event.target.value)}>
                    {signatures.map((entry, index) => (
                      <option key={entry.id} value={entry.id}>{entry.label || `Signature ${index + 1}`}</option>
                    ))}
                  </select>
                )}
              </div>
              {datesNeeded && (
                <label className="field autosign__date">
                  <span>Date for every contract</span>
                  <input type="date" value={date} disabled={busy} data-testid="batch-date" onChange={(event) => setDate(event.target.value)} />
                </label>
              )}
              <button
                type="button"
                className="button button--primary autosign__go"
                data-testid="sign-all"
                disabled={busy || !signatureId || (datesNeeded && !date)}
                onClick={() => void batch.sign(groups.ready.map((item) => item.key), signatureId, date)}
              >
                {batch.signing
                  ? `Signing ${Math.min(batch.signing.done + 1, batch.signing.total)} of ${batch.signing.total}…`
                  : `Sign ${count(groups.ready.length, 'contract')}`}
              </button>
              {datesNeeded && !date && <p className="hint autosign__hint">Choose the date first.</p>}
            </>
          )}
        </div>
      )}

      {TITLES.filter(([id]) => groups[id].length > 0).map(([id, title]) => (
        <section key={id} className="autosign__group" data-group={id}>
          <header>
            <h2>{title} <span>{groups[id].length}</span></h2>
            {id === 'signed' && (
              <button type="button" className="button" disabled={saving || busy} onClick={() => void save()}>
                {saving ? 'Preparing…' : 'Download all'}
              </button>
            )}
          </header>
          <ul>
            {groups[id].map((item) => (
              <Row key={item.key} item={item} templates={templates ?? []} busy={busy} batch={batch} />
            ))}
          </ul>
        </section>
      ))}
    </section>
  );
}

function Row({ item, templates, busy, batch }: {
  item: Item;
  templates: Template[];
  busy: boolean;
  batch: ReturnType<typeof useAutoSignBatch>;
}) {
  const { row, match } = item;
  const best = match?.candidates[0];
  const [choice, setChoice] = useState('');
  const chosen = choice || best?.template_id || '';
  const about = row
    ? [row.name && row.name !== item.fileName ? item.fileName : null, row.template_name].filter(Boolean).join(' · ')
    : item.step === 'working' ? item.note : '';
  const reasons = item.problem ? [item.problem] : row && row.state !== 'ready' && row.state !== 'signed' ? row.reasons : [];

  return (
    <li className="autosign__row" data-testid="batch-row">
      <div className="autosign__main">
        <strong>{row?.name || item.fileName}</strong>
        {about && <span className="hint">{about}</span>}
        {row?.state === 'ready' && !item.problem && (
          <span className="hint">{count(row.signatures, 'signature')}, {count(row.dates, 'date')}</span>
        )}
        {item.step === 'stored' && (!row || row.state === 'checking') && <span className="hint">Checking…</span>}
        {item.step === 'error' && <span className="hint hint--error">{item.note}</span>}
        {item.step === 'ask-duplicate' && (
          <span className="hint">{item.duplicateOf ? 'This file was uploaded before.' : 'The same file is already in this list.'}</span>
        )}
        {item.step === 'ask-template' && (
          <>
            <span className="hint">
              {best
                ? `Check the template. ${best.absent.length ? `${best.name} has words this file does not: ${best.absent.join(', ')}.` : 'More than one fits.'}`
                : 'No template fits this file.'}
            </span>
            <span className="autosign__choose">
              <select aria-label={`Template for ${item.fileName}`} value={chosen} onChange={(event) => setChoice(event.target.value)}>
                <option value="" disabled>Choose a template</option>
                {templates.map((template) => <option key={template.id} value={template.id}>{template.name}</option>)}
              </select>
              <button type="button" className="button button--small" disabled={!chosen} onClick={() => batch.chooseTemplate(item.key, chosen)}>Use this</button>
            </span>
          </>
        )}
        {reasons.length > 0 && <ul className="autosign__reasons">{reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul>}
      </div>
      <div className="autosign__actions">
        {item.step === 'ask-duplicate' && (
          <>
            {item.duplicateOf && <a className="button button--small" href={`/contracts/${item.duplicateOf}`} target="_blank" rel="noreferrer">See it</a>}
            <button type="button" className="button button--small" onClick={() => batch.addAnyway(item.key)}>Add anyway</button>
          </>
        )}
        {item.canRetry && !item.signing && row?.state !== 'signed' && (
          <button type="button" className="button button--small" disabled={busy} onClick={() => batch.retry(item.key)}>Try again</button>
        )}
        {item.contractId && (
          // A new tab: uploads still running on this page go on.
          <a
            className="button button--small"
            href={`/contracts/${item.contractId}/${row?.state === 'signed' ? 'final' : row?.state === 'needs_you' ? 'review' : 'sign'}`}
            target="_blank"
            rel="noreferrer"
          >
            Open
          </a>
        )}
        <button type="button" className="button button--small button--ghost" disabled={busy} aria-label={`Take ${item.fileName} off this list`}
          title="Take off this list" onClick={() => batch.remove(item.key)}>✕</button>
      </div>
    </li>
  );
}

function Drop({ first, disabled, onFiles }: { first: boolean; disabled: boolean; onFiles: (files: File[]) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const drop = (event: DragEvent) => {
    event.preventDefault();
    setOver(false);
    if (!disabled) onFiles(Array.from(event.dataTransfer.files));
  };
  return (
    <div
      className={`autosign__drop${first ? ' is-first' : ''}${over ? ' is-over' : ''}`}
      onDragOver={(event) => { event.preventDefault(); setOver(true); }}
      onDragLeave={() => setOver(false)}
      onDrop={drop}
    >
      {first && <p>Add filled contracts. Each one is matched to its template and checked. Nothing is signed until you press Sign.</p>}
      <button type="button" className={`button${first ? ' button--primary' : ''}`} disabled={disabled} onClick={() => input.current?.click()}>
        {first ? 'Choose contracts' : 'Add more'}
      </button>
      <span className="hint">or drop PDF files here</span>
      <input
        ref={input}
        type="file"
        multiple
        hidden
        accept="application/pdf,.pdf"
        data-testid="batch-files"
        onChange={(event) => {
          onFiles(Array.from(event.target.files ?? []));
          event.target.value = '';
        }}
      />
    </div>
  );
}
