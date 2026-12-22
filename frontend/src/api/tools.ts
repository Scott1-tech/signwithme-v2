import { api, ApiError, tokenStore } from './client';

export interface ToolResult {
  blob: Blob;
  filename: string;
  notes: string[];
}

export interface PdfFacts {
  page_count: number;
  metadata: Record<'title' | 'author' | 'subject' | 'keywords' | 'creator' | 'producer', string> & {
    created: string | null;
    modified: string | null;
  };
  /** "1 Introduction" a line, a dash per level: what the Bookmarks tool takes back. */
  bookmarks: string;
}

export const toolsApi = {
  inspect: (file: File) => {
    const form = new FormData();
    form.append('file', file);
    return api.upload<PdfFacts>('/api/tools/inspect', form);
  },

  /** The answer is the file itself; its name and any notes come in headers. */
  async run(tool: string, files: File[], options: unknown, signal: AbortSignal): Promise<ToolResult> {
    const form = new FormData();
    files.forEach((file) => form.append('files', file));
    form.append('options', JSON.stringify(options));
    const token = tokenStore.get();
    const response = await fetch(`/api/tools/${tool}`, {
      method: 'POST',
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      body: form,
      signal,
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      const message =
        data.message ??
        (response.status === 413 ? 'These files are too large.' : `The server could not do this (${response.status}).`);
      throw new ApiError(response.status, data.error ?? 'http_error', message, data.details ?? {});
    }
    return {
      blob: await response.blob(),
      filename: decodeURIComponent(response.headers.get('X-Tool-Filename') ?? 'result.pdf'),
      notes: JSON.parse(decodeURIComponent(response.headers.get('X-Tool-Notes') ?? '[]')),
    };
  },
};
