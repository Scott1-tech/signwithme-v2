import { useEffect, useState } from 'react';
import { documentApi, type ContentOp, type FitMode, type TextFitResult } from '../../api/document';

export function fitMessage(result: TextFitResult, fit?: FitMode): string {
  if (!result.fits) {
    if (result.code === 'text_overflow') {
      if (result.reason === 'collision') return 'This edit reaches nearby text. Shorten the wording or adjust the text box.';
      if (result.reason === 'page_edge') return 'This edit crosses the page edge. Shorten the wording or move the text box.';
      return 'The replacement exceeds the text box. Shorten it or change Text fit.';
    }
    if (result.code === 'undrawable_character') return 'The selected font cannot print one of these characters.';
    return 'This text cannot be placed as written. Check the wording and the selected line.';
  }
  const font = result.font === 'editor' ? ' The new characters use the editor font.'
    : result.font === 'mixed' ? ' Some new characters use the editor font.'
    : result.font === 'original' ? ' The new characters use the original font.' : '';
  if (result.warnings.includes('text_overflow')) {
    // 'shrink' that still needed more room: the text is kept at its own size and continues below.
    return (fit && fit !== 'overflow' ? 'The text continues on a new line.' : 'Overlap is allowed for this edit.') + font;
  }
  if (result.warnings.includes('text_shrunk')) return 'Fits at a smaller type size.' + font;
  return 'Fits the selected layout.' + font;
}

export function useLiveFit(contract: string | undefined, version: number | null, op: ContentOp | null) {
  const payload = op?.kind === 'text.replace' ? JSON.stringify(op) : '';
  const [checked, setChecked] = useState<{ key: string; message: string; blocked: boolean } | null>(null);
  const key = JSON.stringify([contract, version, payload]);
  useEffect(() => {
    if (!contract || !version || !payload) return;
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      const candidate: ContentOp = JSON.parse(payload);
      try {
        const result = await documentApi.checkTextFit(contract, version, candidate.page_uid, [candidate], controller.signal);
        if (!controller.signal.aborted) {
          const fit = candidate.kind === 'text.replace' ? candidate.fit : undefined;
          setChecked({ key, message: fitMessage(result, fit), blocked: !result.fits });
        }
      } catch {
        if (!controller.signal.aborted) setChecked({ key, blocked: false, message: 'Live check unavailable. Apply changes will check the PDF.' });
      }
    }, 450);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [contract, version, payload, key]);
  if (!payload) return null;
  return checked?.key === key ? checked : { message: 'Checking text fit…', blocked: false };
}
