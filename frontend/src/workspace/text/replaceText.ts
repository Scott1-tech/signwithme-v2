import { isTextOp, MAX_OPS, MAX_TEXT_CHARS, MAX_BODY_BYTES, type ContentOp, type DocumentOp, type TextRunStyle } from '../../api/document';
import { buildRuns, editOf, opFor } from './textOps';
import type { EditableBlock } from './useServerTextModel';

export interface FoundLine {
  block: EditableBlock;
  page: number;
  text: string;
  starts: number[];
}

export function occurrences(text: string, find: string): number[] {
  const starts: number[] = [];
  if (!find) return starts;
  for (let at = text.indexOf(find); at >= 0; at = text.indexOf(find, at + find.length)) starts.push(at);
  return starts;
}

export const matchKey = (line: FoundLine, start: number) => `${line.block.pageUid}:${line.block.id}:${start}`;

function replaceRuns(runs: TextRunStyle[], starts: number[], find: string, replacement: string) {
  const output: TextRunStyle[] = [];
  let match = 0;
  let skippedUntil = 0;
  let base = 0;
  for (const run of runs) {
    const end = base + run.text.length;
    let cursor = Math.max(base, skippedUntil);
    let text = '';
    while (match < starts.length && starts[match] < end) {
      const at = starts[match++];
      text += run.text.slice(cursor - base, at - base) + replacement;
      cursor = skippedUntil = at + find.length;
    }
    if (cursor < end) text += run.text.slice(cursor - base);
    if (text) output.push({ ...run, text });
    base = end;
  }
  return output;
}

export function replacementPlan(ops: DocumentOp[], lines: FoundLine[], selected: ReadonlySet<string>,
  find: string, replacement: string, newId: () => string) {
  const changes = new Map<string, ContentOp | null>();
  const existing = new Map(ops.filter(isTextOp).map(op => [`${op.page_uid}:${op.target.block_id}`, op]));
  const pages = new Map<string, number>();
  for (const line of lines) {
    const starts = line.starts.filter(at => selected.has(matchKey(line, at)));
    if (!starts.length) continue;
    const block = line.block;
    const key = `${block.pageUid}:${block.id}`;
    const previous = existing.get(key);
    const edit = editOf(block, previous);
    if (edit.text !== line.text) throw new Error('The draft changed. Find matches again.');
    const currentRuns = previous?.kind === 'text.replace' ? previous.runs : buildRuns(block, block.text, null);
    const runs = replaceRuns(currentRuns, starts, find, replacement);
    const text = runs.map(run => run.text).join('');
    if ([...text].length > MAX_TEXT_CHARS || runs.length > 200) throw new Error(`Page ${line.page} exceeds the text limit for one edit.`);
    let next = opFor(previous?.id ?? newId(), block, { ...edit, text, fit: 'preserve' });
    if (next?.kind === 'text.replace') next.runs = runs;
    if (!next && previous?.kind === 'text.replace' && JSON.stringify(runs) !== JSON.stringify(buildRuns(block, block.text, null))) {
      next = { ...previous, runs, fit: 'preserve' };
    }
    changes.set(key, next);
    pages.set(block.pageUid, line.page);
  }
  const after = ops.filter(op => !(isTextOp(op) && changes.has(`${op.page_uid}:${op.target.block_id}`)));
  for (const change of changes.values()) if (change) after.push(change);
  if (after.length > MAX_OPS || new TextEncoder().encode(JSON.stringify({ ops: after })).length > MAX_BODY_BYTES) {
    throw new Error('The draft is too large. Select fewer occurrences or save the current version first.');
  }
  return { after, pages };
}
