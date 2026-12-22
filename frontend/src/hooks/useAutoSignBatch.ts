import { useCallback, useEffect, useRef, useState } from 'react';
import { autoSignApi, type BatchRow, type TemplateMatch } from '../api/autoSign';
import { contractsApi } from '../api/contracts';
import { ApiError } from '../api/client';
import { pdfFileProblem } from '../lib/contractUpload';
import { sha256Hex } from '../lib/sha256';

export interface Item {
  key: string;
  fileName: string;
  /** `working` in the browser's queue; `ask` waits for the user; `stored` lives on the server. */
  step: 'working' | 'ask-template' | 'ask-duplicate' | 'stored' | 'error';
  note: string;
  match: TemplateMatch | null;
  /** The earlier contract this file was already uploaded as, or null for one in this same list. */
  duplicateOf: string | null;
  row: BatchRow | null;
  contractId: string | null;
  signing: boolean;
  /** Why the last attempt to sign it failed. */
  problem: string | null;
  canRetry: boolean;
}

/** Survives a reload (not the browser): stored contracts are found again by id. */
const STORE_KEY = 'swm.autoSign';
const MAX_ROWS = 200;
const AT_ONCE = 2;
const POLL_MS = 2500;

const words = (cause: unknown, fallback: string) =>
  cause instanceof TypeError ? 'The connection dropped. Try again.' : cause instanceof Error ? cause.message : fallback;

function restore(): Item[] {
  try {
    const saved: unknown = JSON.parse(sessionStorage.getItem(STORE_KEY) ?? '[]');
    if (!Array.isArray(saved)) return [];
    return saved
      .filter((entry) => entry && typeof entry.contractId === 'string' && typeof entry.fileName === 'string')
      .map((entry) => ({ ...blank(entry.contractId, entry.fileName), step: 'stored', contractId: entry.contractId }));
  } catch {
    return [];
  }
}

const blank = (key: string, fileName: string): Item => ({
  key, fileName, step: 'working', note: 'Waiting…', match: null, duplicateOf: null,
  row: null, contractId: null, signing: false, problem: null, canRetry: false,
});

/**
 * The batch behind the Auto sign page. Each file goes: duplicate? -> which
 * template? -> upload -> the server reads and checks it. Whatever is not
 * certain stops and asks; nothing is signed until `sign` is called.
 */
export function useAutoSignBatch() {
  const [items, setItems] = useState<Item[]>(restore);
  const live = useRef(items);
  live.current = items;
  const files = useRef(new Map<string, File>());
  const hashes = useRef(new Map<string, string>());
  const queue = useRef<Array<() => Promise<void>>>([]);
  const active = useRef(0);
  const gone = useRef(false);
  const counter = useRef(0);

  const patch = useCallback((key: string, change: Partial<Item>) => {
    if (!gone.current) setItems((current) => current.map((item) => (item.key === key ? { ...item, ...change } : item)));
  }, []);

  useEffect(() => {
    gone.current = false;
    return () => {
      gone.current = true;
      queue.current = [];
    };
  }, []);

  useEffect(() => {
    try {
      const stored = items.filter((item) => item.contractId).map(({ contractId, fileName }) => ({ contractId, fileName }));
      sessionStorage.setItem(STORE_KEY, JSON.stringify(stored));
    } catch {
      /* private mode: the list simply does not survive a reload */
    }
  }, [items]);

  const pump = useCallback(() => {
    while (active.current < AT_ONCE && queue.current.length) {
      const job = queue.current.shift()!;
      active.current += 1;
      void job().finally(() => {
        active.current -= 1;
        pump();
      });
    }
  }, []);

  /** Run `work` for one file; it is dropped when the row was removed meanwhile. */
  const enqueue = useCallback((key: string, work: (file: File) => Promise<void>) => {
    queue.current.push(async () => {
      const file = files.current.get(key);
      if (!file || gone.current) return;
      try {
        await work(file);
      } catch (cause) {
        patch(key, { step: 'error', note: words(cause, 'This file could not be added'), canRetry: files.current.has(key) });
      }
    });
    pump();
  }, [patch, pump]);

  const upload = useCallback(async (key: string, file: File, templateId: string) => {
    patch(key, { step: 'working', note: 'Uploading…' });
    const made = await contractsApi.upload(templateId, file);
    files.current.delete(key);
    patch(key, { step: 'stored', contractId: made.contract_id, note: '' });
  }, [patch]);

  const findTemplate = useCallback(async (key: string, file: File) => {
    patch(key, { step: 'working', note: 'Finding the template…', duplicateOf: null });
    const match = await autoSignApi.match(file);
    if (!files.current.has(key)) return;
    if (match.certain) {
      patch(key, { match });
      await upload(key, file, match.candidates[0].template_id);
    } else if (match.scanned) {
      patch(key, { step: 'error', match, note: 'This is a scan: a picture with no text to read. Ask for the original PDF.' });
    } else {
      patch(key, { step: 'ask-template', match, note: '' });
    }
  }, [patch, upload]);

  const add = useCallback((picked: File[]) => {
    const room = MAX_ROWS - live.current.length;
    const next = picked.slice(0, room).map((file) => {
      counter.current += 1;
      const item = blank(`file-${Date.now()}-${counter.current}`, file.name);
      const problem = pdfFileProblem(file);
      if (problem) return { ...item, step: 'error' as const, note: problem };
      files.current.set(item.key, file);
      return item;
    });
    setItems((current) => [...current, ...next]);
    next.filter((item) => item.step === 'working').forEach(({ key }) =>
      enqueue(key, async (file) => {
        patch(key, { note: 'Reading…' });
        const hash = await sha256Hex(await file.arrayBuffer());
        const twin = [...hashes.current].some(([other, value]) => other !== key && value === hash);
        hashes.current.set(key, hash);
        const earlier = twin ? [] : (await contractsApi.duplicates(hash).catch(() => ({ duplicates: [] }))).duplicates;
        if (!files.current.has(key)) return;
        if (twin || earlier.length) {
          patch(key, { step: 'ask-duplicate', duplicateOf: earlier[0]?.id ?? null, note: '' });
          return;
        }
        await findTemplate(key, file);
      }),
    );
    return picked.length - next.length;
  }, [enqueue, findTemplate, patch]);

  const addAnyway = useCallback((key: string) => {
    patch(key, { canRetry: false, step: 'working', note: 'Waiting…' });
    enqueue(key, (file) => findTemplate(key, file));
  }, [enqueue, findTemplate, patch]);

  const chooseTemplate = useCallback((key: string, templateId: string) => {
    patch(key, { step: 'working', note: 'Waiting…' });
    enqueue(key, (file) => upload(key, file, templateId));
  }, [enqueue, patch, upload]);

  /** A stored contract goes back to "ready"; a file starts again. */
  const retry = useCallback((key: string) => {
    if (live.current.find((item) => item.key === key)?.contractId) patch(key, { problem: null, canRetry: false });
    else addAnyway(key);
  }, [addAnyway, patch]);

  /** Takes it off this list only; a stored contract stays on the dashboard. */
  const remove = useCallback((key: string) => {
    files.current.delete(key);
    hashes.current.delete(key);
    setItems((current) => current.filter((item) => item.key !== key));
  }, []);

  const [offline, setOffline] = useState(false);
  const refresh = useCallback(async () => {
    const asked = live.current.filter((item) => item.contractId && !item.signing).map((item) => item.contractId!);
    if (!asked.length) return;
    try {
      const rows = new Map((await autoSignApi.status(asked)).map((row) => [row.contract_id, row]));
      if (gone.current) return;
      setOffline(false);
      setItems((current) =>
        current.flatMap((item) => {
          if (!item.contractId || !asked.includes(item.contractId) || item.signing) return [item];
          const row = rows.get(item.contractId);
          // Deleted since: it is no longer there to sign.
          return row ? [{ ...item, row }] : [];
        }),
      );
    } catch (cause) {
      if (!(cause instanceof ApiError && cause.status === 401)) setOffline(true);
    }
  }, []);

  // Ask while something is still being checked, and when the user comes back
  // from fixing a contract in another tab.
  const waiting = items.some((item) => item.contractId && (!item.row || item.row.state === 'checking'));
  useEffect(() => {
    if (!waiting) return undefined;
    let timer = 0;
    let stopped = false;
    const tick = async () => {
      await refresh();
      if (!stopped) timer = window.setTimeout(() => void tick(), POLL_MS);
    };
    timer = window.setTimeout(() => void tick(), 300);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [waiting, refresh]);
  useEffect(() => {
    const back = () => document.visibilityState === 'visible' && void refresh();
    window.addEventListener('focus', back);
    document.addEventListener('visibilitychange', back);
    return () => {
      window.removeEventListener('focus', back);
      document.removeEventListener('visibilitychange', back);
    };
  }, [refresh]);

  const [signing, setSigning] = useState<{ done: number; total: number } | null>(null);
  /** One after another: a failure is that contract's own, and the rest go on. */
  const sign = useCallback(async (keys: string[], signatureId: string, date: string) => {
    setSigning({ done: 0, total: keys.length });
    for (const [index, key] of keys.entries()) {
      const id = live.current.find((item) => item.key === key)?.contractId;
      if (gone.current) return;
      if (id) {
        patch(key, { signing: true, problem: null });
        try {
          patch(key, { row: await autoSignApi.sign(id, signatureId, date), signing: false });
        } catch (cause) {
          patch(key, { signing: false, problem: words(cause, 'It could not be signed'), canRetry: true });
        }
      }
      if (!gone.current) setSigning({ done: index + 1, total: keys.length });
    }
    if (!gone.current) setSigning(null);
    // A lost answer may still have been a signature: ask what is true now.
    await refresh();
  }, [patch, refresh]);

  return { items, add, addAnyway, retry, chooseTemplate, remove, sign, signing, offline };
}
