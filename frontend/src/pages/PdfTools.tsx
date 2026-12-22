import { useEffect, useMemo, useRef, useState, type DragEvent, type FormEvent } from 'react';
import { Link, useParams } from 'react-router-dom';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import { toolsApi, type PdfFacts, type ToolResult } from '../api/tools';
import { PageThumb, useLocalPdf } from '../components/PageThumb';
import { formatBytes, MAX_UPLOAD_BYTES } from '../lib/contractUpload';
import { optionsOf, pagesOf, rangeText, TOOL_GROUPS, TOOLS_BY_ID, type Field, type Tool, type Values } from '../lib/pdfTools';
import '../styles/tools.css';

/** One route element for the list and every tool: `key` gives each tool a clean form. */
export function PdfTools() {
  const { toolId } = useParams();
  const tool = toolId ? TOOLS_BY_ID.get(toolId) : undefined;
  return tool ? <ToolForm key={tool.id} tool={tool} /> : <ToolList />;
}

function ToolList() {
  const [query, setQuery] = useState('');
  const wanted = query.trim().toLowerCase();
  const groups = TOOL_GROUPS.map((group) => ({
    ...group,
    tools: group.tools.filter((tool) => `${tool.name} ${tool.about}`.toLowerCase().includes(wanted)),
  })).filter((group) => group.tools.length > 0);

  return (
    <section className="page tools">
      <header className="page__header">
        <h1>PDF tools</h1>
        <input
          type="search"
          className="tools__search"
          placeholder="Find a tool"
          aria-label="Find a tool"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
      </header>
      {groups.map((group) => (
        <section key={group.name} className="tools__group">
          <h2>{group.name}</h2>
          <ul className="tools__list">
            {group.tools.map((tool) => (
              <li key={tool.id}>
                <Link to={`/tools/${tool.id}`} className="tools__link">
                  <strong>{tool.name}</strong>
                  <span>{tool.about}</span>
                </Link>
              </li>
            ))}
          </ul>
        </section>
      ))}
      {groups.length === 0 && <p className="empty">No tool matches “{query.trim()}”.</p>}
      <p className="hint">
        To edit text, fill in forms, redact or sign, <Link to="/contracts/new">upload the document</Link> and open it in the editor.
      </p>
    </section>
  );
}

interface Placed {
  key: number;
  page: number;
  turn: number;
}

function ToolForm({ tool }: { tool: Tool }) {
  const many = tool.files === 'many' || tool.files === 'images';
  const [files, setFiles] = useState<File[]>([]);
  const [values, setValues] = useState<Values>(() => Object.fromEntries(tool.fields.map((f) => [f.name, f.value])));
  const [order, setOrder] = useState<Placed[]>([]);
  const [facts, setFacts] = useState<PdfFacts | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<(ToolResult & { url: string }) | null>(null);
  const running = useRef<AbortController | null>(null);
  const doc = useLocalPdf(tool.grid ? files[0] ?? null : null);

  const total = files.reduce((sum, file) => sum + file.size, 0);
  const tooBig = total > MAX_UPLOAD_BYTES;
  const shown = tool.fields.filter((field) => !field.when || field.when(values));

  useEffect(() => () => running.current?.abort(), []);
  useEffect(() => () => {
    if (result) URL.revokeObjectURL(result.url);
  }, [result]);
  // A result belongs to the files and options it was made from.
  useEffect(() => setResult(null), [files, values, order]);

  useEffect(() => {
    setOrder(doc ? Array.from({ length: doc.numPages }, (_, i) => ({ key: i, page: i + 1, turn: 0 })) : []);
  }, [doc]);

  useEffect(() => {
    setFacts(null);
    if (!tool.prefill || !files[0]) return undefined;
    let cancelled = false;
    toolsApi
      .inspect(files[0])
      .then((found) => {
        if (cancelled) return;
        setFacts(found);
        const { title, author, subject, keywords, creator } = found.metadata;
        setValues((current) => ({
          ...current,
          ...(tool.prefill === 'metadata' ? { title, author, subject, keywords, creator } : { lines: found.bookmarks }),
        }));
      })
      .catch((cause) => !cancelled && setError(cause instanceof Error ? cause.message : 'Could not read this file'));
    return () => {
      cancelled = true;
    };
  }, [files, tool.prefill]);

  const add = (picked: File[]) => {
    if (picked.length === 0) return;
    setError(null);
    const fits = picked.filter((file) =>
      tool.files === 'images' ? /\.(jpe?g|png|webp|tiff?|bmp|gif)$/i.test(file.name) : /\.pdf$/i.test(file.name),
    );
    if (fits.length < picked.length) {
      setError(tool.files === 'images' ? 'Choose JPG, PNG, WEBP, TIFF or BMP pictures.' : 'Choose PDF files.');
    }
    if (fits.length) setFiles((current) => (many ? [...current, ...fits] : [fits[0]]));
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setResult(null);
    const controller = new AbortController();
    running.current = controller;
    try {
      const options =
        tool.grid === 'arrange'
          ? { order: order.map(({ page, turn }) => ({ page, rotate: ((turn % 360) + 360) % 360 })) }
          : optionsOf(tool, values);
      const done = await toolsApi.run(tool.id, files, options, controller.signal);
      const url = URL.createObjectURL(done.blob);
      setResult({ ...done, url });
      const link = document.createElement('a');
      link.href = url;
      link.download = done.filename;
      link.click();
    } catch (cause) {
      if (controller.signal.aborted) return;
      setError(
        cause instanceof TypeError
          ? 'Could not reach the server. Check your connection and try again.'
          : cause instanceof Error ? cause.message : 'This did not work',
      );
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  };

  const missing =
    files.length < (tool.minFiles ?? 1) ||
    (tool.grid === 'arrange' && order.length === 0) ||
    (Boolean(tool.prefill) && !facts) ||
    shown.some((field) => field.required && !String(values[field.name]).trim());
  const picking = tool.grid === 'pick' && shown.some((field) => field.type === 'pages');

  return (
    <section className="page tools">
      <p className="tools__back"><Link to="/tools">All PDF tools</Link></p>
      <header className="page__header">
        <div>
          <h1>{tool.name}</h1>
          <p className="tools__about">{tool.about}. Your file is not stored, and the original does not change.</p>
        </div>
      </header>

      <form onSubmit={(event) => void submit(event)}>
        <FilePicker tool={tool} many={many} files={files} disabled={busy} onAdd={add} onChange={setFiles} />
        {tooBig && <p className="alert alert--error">These files are {formatBytes(total)}. The limit is {formatBytes(MAX_UPLOAD_BYTES)}.</p>}

        {files.length > 0 && shown.length > 0 && (
          <fieldset className="card tools__fields" disabled={busy || (Boolean(tool.prefill) && !facts)}>
            <legend className="tools__legend">Options</legend>
            {shown.map((field) => (
              <OptionField
                key={field.name}
                field={field}
                value={values[field.name]}
                onChange={(value) => setValues((current) => ({ ...current, [field.name]: value }))}
              />
            ))}
            {tool.id === 'metadata' && facts && (
              <p className="hint tools__wide">
                Created {day(facts.metadata.created)}. Last changed {day(facts.metadata.modified)}; saving sets this to now.
              </p>
            )}
          </fieldset>
        )}

        {error && <p className="alert alert--error" role="alert">{error}</p>}
        {result && (
          <div className="alert alert--good" role="status">
            <p>
              <strong>{result.filename}</strong> is ready ({formatBytes(result.blob.size)}).{' '}
              <a href={result.url} download={result.filename}>Download again</a>
            </p>
            {result.notes.map((note) => <p key={note}>{note}</p>)}
          </div>
        )}
        {files.length > 0 && (
          <button type="submit" className="button button--primary tools__run" disabled={busy || missing || tooBig}>
            {busy ? 'Working…' : tool.action}
          </button>
        )}

        {doc && picking && (
          <PickGrid
            doc={doc}
            text={String(values.pages)}
            disabled={busy}
            onChange={(text) => setValues((current) => ({ ...current, pages: text }))}
          />
        )}
        {doc && tool.grid === 'arrange' && <ArrangeGrid doc={doc} order={order} disabled={busy} onChange={setOrder} />}
      </form>
    </section>
  );
}

const day = (value: string | null) =>
  value ? new Date(value).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' }) : 'date unknown';

function FilePicker({ tool, many, files, disabled, onAdd, onChange }: {
  tool: Tool;
  many: boolean;
  files: File[];
  disabled: boolean;
  onAdd: (files: File[]) => void;
  onChange: (files: File[]) => void;
}) {
  const [over, setOver] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const what = tool.files === 'images' ? 'pictures' : many ? 'PDF files' : 'a PDF';
  const move = (from: number, to: number) => {
    const next = [...files];
    next.splice(to, 0, ...next.splice(from, 1));
    onChange(next);
  };
  const drop = (event: DragEvent) => {
    event.preventDefault();
    setOver(false);
    if (!disabled) onAdd(Array.from(event.dataTransfer.files));
  };
  return (
    <div
      className={`tools__drop${over ? ' is-over' : ''}${files.length ? ' has-files' : ''}`}
      onDragOver={(event) => { event.preventDefault(); setOver(true); }}
      onDragLeave={() => setOver(false)}
      onDrop={drop}
    >
      {files.length > 0 && (
        <ol className="tools__files">
          {files.map((file, index) => (
            <li key={`${index}-${file.name}-${file.size}`}>
              <span className="tools__file-name">{file.name}</span>
              <span className="hint">{formatBytes(file.size)}</span>
              {many && files.length > 1 && (
                <>
                  <button type="button" className="button button--small" aria-label={`Move ${file.name} up`}
                    disabled={disabled || index === 0} onClick={() => move(index, index - 1)}>↑</button>
                  <button type="button" className="button button--small" aria-label={`Move ${file.name} down`}
                    disabled={disabled || index === files.length - 1} onClick={() => move(index, index + 1)}>↓</button>
                </>
              )}
              <button type="button" className="button button--small" aria-label={`Remove ${file.name}`}
                disabled={disabled} onClick={() => onChange(files.filter((_, i) => i !== index))}>Remove</button>
            </li>
          ))}
        </ol>
      )}
      <button type="button" className={`button${files.length ? '' : ' button--primary'}`} disabled={disabled} onClick={() => input.current?.click()}>
        {files.length === 0 ? `Choose ${what}` : many ? 'Add more' : 'Choose another'}
      </button>
      {files.length === 0 && <span className="hint">or drop {many ? 'them' : 'it'} here</span>}
      <input
        ref={input}
        type="file"
        hidden
        multiple={many}
        data-testid="tool-files"
        accept={tool.files === 'images' ? 'image/jpeg,image/png,image/webp,image/tiff,image/bmp,image/gif' : 'application/pdf,.pdf'}
        onChange={(event) => {
          onAdd(Array.from(event.target.files ?? []));
          event.target.value = '';
        }}
      />
    </div>
  );
}

function OptionField({ field, value, onChange }: {
  field: Field;
  value: string | number | boolean;
  onChange: (value: string | number | boolean) => void;
}) {
  if (field.type === 'check') {
    return (
      <label className="tools__check">
        <input type="checkbox" checked={Boolean(value)} onChange={(event) => onChange(event.target.checked)} />
        {field.label}
      </label>
    );
  }
  const wide = field.type === 'textarea' || field.type === 'pages';
  return (
    <label className={`field${wide ? ' tools__wide' : ''}`}>
      <span>{field.label}</span>
      {field.type === 'select' ? (
        <select
          value={String(value)}
          onChange={(event) => onChange(field.options!.find(([id]) => String(id) === event.target.value)![0])}
        >
          {field.options!.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select>
      ) : field.type === 'textarea' ? (
        <textarea className="field__textarea" rows={8} value={String(value)} placeholder={field.placeholder}
          onChange={(event) => onChange(event.target.value)} />
      ) : field.type === 'number' ? (
        <input type="number" required value={value === '' ? '' : Number(value)} min={field.min} max={field.max} step={field.step ?? 1}
          onChange={(event) => onChange(event.target.value === '' ? '' : Number(event.target.value))} />
      ) : (
        <input type={field.type === 'pages' ? 'text' : field.type} value={String(value)} placeholder={field.placeholder}
          autoComplete={field.type === 'password' ? 'new-password' : 'off'} onChange={(event) => onChange(event.target.value)} />
      )}
      {field.help && <small className="hint">{field.help}</small>}
    </label>
  );
}

function PickGrid({ doc, text, disabled, onChange }: {
  doc: PDFDocumentProxy;
  text: string;
  disabled: boolean;
  onChange: (text: string) => void;
}) {
  const picked = useMemo(() => pagesOf(text, doc.numPages), [text, doc]);
  return (
    <div className="tools__grid" role="group" aria-label="Pages">
      {Array.from({ length: doc.numPages }, (_, i) => i + 1).map((page) => (
        <button
          key={page}
          type="button"
          className={`tools__page${picked.has(page) ? ' is-picked' : ''}`}
          aria-pressed={picked.has(page)}
          aria-label={`Page ${page}`}
          disabled={disabled}
          onClick={() => {
            const next = new Set(picked);
            if (!next.delete(page)) next.add(page);
            onChange(rangeText(next));
          }}
        >
          <PageThumb doc={doc} page={page} />
          <span>{page}</span>
        </button>
      ))}
    </div>
  );
}

function ArrangeGrid({ doc, order, disabled, onChange }: {
  doc: PDFDocumentProxy;
  order: Placed[];
  disabled: boolean;
  onChange: (order: Placed[]) => void;
}) {
  const [dragged, setDragged] = useState<number | null>(null);
  const [target, setTarget] = useState<number | null>(null);
  const nextKey = useRef(doc.numPages);
  const move = (from: number, to: number) => {
    if (to < 0 || to >= order.length || from === to) return;
    const next = [...order];
    next.splice(to, 0, ...next.splice(from, 1));
    onChange(next);
  };
  const change = (index: number, turn: number) =>
    onChange(order.map((item, i) => (i === index ? { ...item, turn: item.turn + turn } : item)));
  return (
    <>
      <p className="hint">Drag pages into order.</p>
      <ol className="tools__grid">
        {order.map((item, index) => (
          <li
            key={item.key}
            className={`tools__page${target === index && dragged !== index ? ' is-target' : ''}${dragged === index ? ' is-dragged' : ''}`}
            data-testid="arrange-page"
            data-page={item.page}
            draggable={!disabled}
            onDragStart={(event) => {
              event.dataTransfer.effectAllowed = 'move';
              event.dataTransfer.setData('text/plain', String(item.page));
              setDragged(index);
            }}
            onDragOver={(event) => {
              if (dragged === null) return;
              event.preventDefault();
              setTarget(index);
            }}
            onDrop={(event) => {
              event.preventDefault();
              if (dragged !== null) move(dragged, index);
            }}
            onDragEnd={() => { setDragged(null); setTarget(null); }}
          >
            <PageThumb doc={doc} page={item.page} turn={item.turn} />
            <span>Page {item.page}</span>
            <span className="tools__page-actions">
              <button type="button" title="Move earlier" aria-label={`Move page ${item.page} earlier`} disabled={disabled || index === 0} onClick={() => move(index, index - 1)}>←</button>
              <button type="button" title="Move later" aria-label={`Move page ${item.page} later`} disabled={disabled || index === order.length - 1} onClick={() => move(index, index + 1)}>→</button>
              <button type="button" title="Rotate right" aria-label={`Rotate page ${item.page}`} disabled={disabled} onClick={() => change(index, 90)}>⟳</button>
              <button type="button" title="Copy" aria-label={`Copy page ${item.page}`} disabled={disabled} onClick={() => {
                nextKey.current += 1;
                onChange([...order.slice(0, index + 1), { ...item, key: nextKey.current }, ...order.slice(index + 1)]);
              }}>⧉</button>
              <button type="button" title="Delete" aria-label={`Delete page ${item.page}`} disabled={disabled || order.length === 1} onClick={() => onChange(order.filter((_, i) => i !== index))}>✕</button>
            </span>
          </li>
        ))}
      </ol>
    </>
  );
}
