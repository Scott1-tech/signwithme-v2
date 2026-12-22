import { ApiError, api, tokenStore } from './client';

export interface TemplateMatch {
  candidates: Array<{ template_id: string; name: string; absent: string[] }>;
  certain: boolean;
  scanned: boolean;
}

export interface BatchRow {
  contract_id: string;
  state: 'checking' | 'ready' | 'needs_you' | 'failed' | 'signed';
  reasons: string[];
  /** The contractor's name, as typed or as read from the form. */
  name: string | null;
  template_name: string | null;
  /** Places a signature / a date would go. */
  signatures: number;
  dates: number;
}

export const autoSignApi = {
  match: (file: File) => {
    const form = new FormData();
    form.append('file', file);
    return api.upload<TemplateMatch>('/api/auto-sign/match', form);
  },
  status: (ids: string[]) => api.post<BatchRow[]>('/api/auto-sign/status', { contract_ids: ids }),
  sign: (id: string, signatureId: string, date: string) =>
    api.post<BatchRow>(`/api/auto-sign/${id}`, { signature_id: signatureId, contract_date: date || null }),

  async download(items: Array<{ contract_id: string; name: string }>): Promise<Blob> {
    const token = tokenStore.get();
    const response = await fetch('/api/auto-sign/download', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      body: JSON.stringify({ items }),
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new ApiError(response.status, data.error ?? 'http_error', data.message ?? 'The download failed');
    }
    return response.blob();
  },
};
