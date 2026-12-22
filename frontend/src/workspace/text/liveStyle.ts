import type { CSSProperties } from 'react';
import { editorFontCss } from '../../lib/editorFonts';
import { fontKey } from '../../lib/textRuns';
import { lineTopFor, styleIndexes, type StyleOverride } from './textOps';
import type { EditableBlock, TextStyle } from './useServerTextModel';

/**
 * How an edited line looks on screen: in the fonts it will be printed in.
 *
 * The server writes new text with the PDF's own font where it can, so the
 * browser shows it in the same one: pdf.js has already loaded it
 * (`usePdfViewer.pageFontFamilies`). A letter that font lacks falls through to
 * the bundled face, letter by letter, as the CSS list says.
 */

/** `fontKey(original name)` -> CSS family pdf.js registered. */
export type PageFonts = ReadonlyMap<string, string>;
export const NO_FONTS: PageFonts = new Map();

export interface LivePart {
  text: string;
  /** Index into `block.styles`. */
  style: number;
}

/** The text cut where its style changes (a bold label, then the value). */
export function livePartsOf(block: EditableBlock, text: string): LivePart[] {
  const parts: LivePart[] = [];
  styleIndexes(block, text).forEach((style, index) => {
    const last = parts[parts.length - 1];
    if (last && last.style === style) last.text += text[index];
    else parts.push({ text: text[index], style });
  });
  return parts;
}

export interface LiveFace {
  style: TextStyle;
  css: Pick<CSSProperties, 'fontFamily' | 'fontWeight' | 'fontStyle' | 'fontSynthesis'>;
  /** The PDF's own font (not the look-alike). */
  own: boolean;
}

/** One style of the block as shown now: the toolbar's choice over the original. */
export function liveFaceOf(block: EditableBlock, index: number, override: StyleOverride | null, fonts: PageFonts): LiveFace {
  const base = block.styles[index] ?? block.style;
  const style: TextStyle = { ...base, ...(override ?? {}) } as TextStyle;
  const kept = style.family === base.family && style.bold === base.bold && style.italic === base.italic;
  const family = kept ? fonts.get(fontKey(block.styleFonts[index])) : undefined;
  return {
    style,
    own: Boolean(family),
    css: {
      fontFamily: family ? `"${family}", ${editorFontCss(style.family)}` : editorFontCss(style.family),
      // pdf.js registers a bold font as a face of its own: asked for in bold
      // it is that face, and nothing is thickened a second time.
      fontWeight: style.bold ? 700 : 400,
      fontStyle: style.italic ? 'italic' : 'normal',
      fontSynthesis: family ? 'none' : undefined,
    },
  };
}

const baselines = new Map<string, number>();

/** From the top of a line box to its baseline, as this browser lays the font out (px). */
function measuredBaseline(css: LiveFace['css'], size: number, lineHeight: number): number {
  const key = [css.fontFamily, css.fontWeight, css.fontStyle, size.toFixed(2), lineHeight.toFixed(2)].join('|');
  let found = baselines.get(key);
  if (found === undefined) {
    const probe = document.createElement('div');
    Object.assign(probe.style, {
      position: 'absolute', visibility: 'hidden', top: '0', left: '0', whiteSpace: 'nowrap', fontFamily: css.fontFamily,
      fontWeight: String(css.fontWeight), fontStyle: css.fontStyle, fontSize: `${size}px`, lineHeight: `${lineHeight}px`,
    });
    const mark = document.createElement('span');
    Object.assign(mark.style, { display: 'inline-block', width: '0', height: '0' });
    probe.append('x', mark);
    document.body.append(probe);
    found = mark.getBoundingClientRect().bottom - probe.getBoundingClientRect().top;
    probe.remove();
    if (baselines.size > 200) baselines.clear();
    baselines.set(key, found);
  }
  return found;
}

/** Top of the first line box (px) that puts the text exactly on `baseline` (pt). */
export function liveTop(face: LiveFace, baseline: number, lineHeight: number, scale: number): number {
  if (!face.own) return lineTopFor(baseline, face.style.family, face.style.size, lineHeight) * scale;
  return baseline * scale - measuredBaseline(face.css, face.style.size * scale, lineHeight * scale);
}

/** What a part sets differently from the line it is in. `lineHeight: 0`: only the line itself decides where the baseline is. */
export const partCss = (face: LiveFace, scale: number): CSSProperties => ({
  ...face.css,
  fontSize: face.style.size * scale,
  color: face.style.color,
  lineHeight: 0,
});
