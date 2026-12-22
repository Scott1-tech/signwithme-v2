/**
 * What the PDF Tools page offers. One entry is one card and one form: the page
 * draws the form from `fields`, whose names are the server's option names
 * (backend/app/api/tools.py).
 */

export type Values = Record<string, string | number | boolean>;

export interface Field {
  name: string;
  label: string;
  type: 'text' | 'number' | 'select' | 'check' | 'password' | 'color' | 'pages' | 'textarea';
  value: string | number | boolean;
  options?: Array<[value: string | number, label: string]>;
  min?: number;
  max?: number;
  step?: number;
  placeholder?: string;
  help?: string;
  required?: boolean;
  when?: (values: Values) => boolean;
}

export interface Tool {
  id: string;
  name: string;
  about: string;
  action: string;
  fields: Field[];
  /** `many`: a list to put in order; `images`: pictures instead of PDFs. */
  files?: 'one' | 'many' | 'images';
  minFiles?: number;
  /** Page pictures: `pick` fills the `pages` field, `arrange` is the organizer. */
  grid?: 'pick' | 'arrange';
  /** Filled from the file itself once it is chosen. */
  prefill?: 'metadata' | 'bookmarks';
}

const POSITIONS: Field['options'] = [
  ['top-left', 'Top left'], ['top-center', 'Top center'], ['top-right', 'Top right'],
  ['bottom-left', 'Bottom left'], ['bottom-center', 'Bottom center'], ['bottom-right', 'Bottom right'],
];
const SIZES: Field['options'] = [
  ['letter', 'Letter'], ['a4', 'A4'], ['legal', 'Legal'], ['a3', 'A3'], ['a5', 'A5'],
];

const pages = (label = 'Pages', required = false): Field => ({
  name: 'pages', label, type: 'pages', value: '', required,
  placeholder: required ? '1-3, 5' : 'All pages', help: 'Click pages below, or type them: 1-3, 5, 8-',
});
const look = (size: number): Field[] => [
  { name: 'font_size', label: 'Text size', type: 'number', value: size, min: 4, max: 72 },
  { name: 'color', label: 'Color', type: 'color', value: '#000000' },
];
const mm = (name: string, label: string, max = 1000): Field => ({
  name, label, type: 'number', value: 0, min: 0, max, step: 0.5,
});
const position = (value: string): Field => ({
  name: 'position', label: 'Place', type: 'select', value, options: POSITIONS,
});

export const TOOL_GROUPS: Array<{ name: string; tools: Tool[] }> = [
  {
    name: 'Merge and split',
    tools: [
      {
        id: 'merge', name: 'Merge', about: 'Join several PDFs into one', action: 'Merge', files: 'many', minFiles: 2,
        fields: [
          { name: 'mode', label: 'Order', type: 'select', value: 'append',
            options: [['append', 'One file after another'], ['alternate', 'Alternate pages']],
            help: 'Alternate joins fronts and backs scanned as two files.' },
          { name: 'title', label: 'Title of the new document', type: 'text', value: '', placeholder: 'Name of the first file' },
          { name: 'bookmarks', label: 'Add a bookmark for each file', type: 'check', value: true, when: (v) => v.mode === 'append' },
        ],
      },
      {
        id: 'split', name: 'Split', about: 'Make several PDFs from one', action: 'Split', grid: 'pick',
        fields: [
          { name: 'mode', label: 'Split', type: 'select', value: 'ranges',
            options: [['ranges', 'By page ranges'], ['every', 'Every few pages'], ['bookmarks', 'By bookmarks'], ['text', 'Where a text appears']] },
          { ...pages('Ranges', true), help: 'Each range becomes a file: 1-3, 4-6, 9', when: (v) => v.mode === 'ranges' },
          { name: 'every', label: 'Pages in each file', type: 'number', value: 1, min: 1, max: 3000, when: (v) => v.mode === 'every' },
          { name: 'text', label: 'Text that starts a new file', type: 'text', value: '', required: true, when: (v) => v.mode === 'text' },
        ],
      },
      { id: 'extract', name: 'Extract pages', about: 'Keep only the pages you pick', action: 'Extract', grid: 'pick', fields: [pages('Pages to keep', true)] },
      {
        id: 'split-half', name: 'Split in half', about: 'Cut two-page scans down the middle', action: 'Split',
        fields: [{ name: 'direction', label: 'Cut', type: 'select', value: 'vertical', options: [['vertical', 'Left and right'], ['horizontal', 'Top and bottom']] }],
      },
    ],
  },
  {
    name: 'Pages',
    tools: [
      { id: 'organize', name: 'Organize', about: 'Reorder, rotate, copy and delete pages', action: 'Save', grid: 'arrange', fields: [] },
      { id: 'delete', name: 'Delete pages', about: 'Remove the pages you pick', action: 'Delete pages', grid: 'pick', fields: [pages('Pages to delete', true)] },
      {
        id: 'rotate', name: 'Rotate', about: 'Turn all pages, or some', action: 'Rotate', grid: 'pick',
        fields: [
          { name: 'angle', label: 'Turn', type: 'select', value: 90, options: [[90, 'Right'], [270, 'Left'], [180, 'Upside down']] },
          pages(),
        ],
      },
      { id: 'crop', name: 'Crop', about: 'Trim the margins', action: 'Crop', grid: 'pick',
        fields: [mm('top', 'Top (mm)'), mm('right', 'Right (mm)'), mm('bottom', 'Bottom (mm)'), mm('left', 'Left (mm)'), pages()] },
      { id: 'resize', name: 'Resize', about: 'Change the paper size', action: 'Resize',
        fields: [{ name: 'size', label: 'Paper', type: 'select', value: 'letter', options: SIZES }, mm('margin', 'Margin (mm)', 50)] },
      {
        id: 'n-up', name: 'Pages per sheet', about: 'Print 2, 4, 6 or 9 on one sheet', action: 'Create',
        fields: [
          { name: 'per_sheet', label: 'Pages on a sheet', type: 'select', value: 2, options: [[2, '2'], [4, '4'], [6, '6'], [9, '9']] },
          { name: 'size', label: 'Paper', type: 'select', value: 'letter', options: SIZES },
        ],
      },
    ],
  },
  {
    name: 'Add to pages',
    tools: [
      {
        id: 'page-numbers', name: 'Page numbers', about: 'Number the pages', action: 'Add numbers', grid: 'pick',
        fields: [
          { name: 'format', label: 'Style', type: 'select', value: 'n',
            options: [['n', '1'], ['page_n', 'Page 1'], ['n_of', '1 / 10'], ['page_n_of', 'Page 1 of 10']] },
          position('bottom-center'),
          { name: 'start', label: 'First number', type: 'number', value: 1, min: 0, max: 1000000 },
          ...look(11), pages(),
        ],
      },
      {
        id: 'header-footer', name: 'Header and footer', about: 'Repeat a text on every page', action: 'Add', grid: 'pick',
        fields: [
          ...(POSITIONS as Array<[string, string]>).map(([name, label]): Field => ({ name: name.replace('-', '_'), label, type: 'text', value: '' })),
          ...look(10), { ...pages(), help: 'In a text, {page} is the page number and {pages} the total.' },
        ],
      },
      {
        id: 'watermark', name: 'Watermark', about: 'Stamp a text across pages', action: 'Add watermark', grid: 'pick',
        fields: [
          { name: 'text', label: 'Text', type: 'text', value: '', placeholder: 'CONFIDENTIAL', required: true },
          { name: 'font_size', label: 'Text size', type: 'number', value: 60, min: 8, max: 300 },
          { name: 'opacity', label: 'Strength (%)', type: 'number', value: 25, min: 5, max: 100 },
          { name: 'angle', label: 'Angle', type: 'number', value: 45, min: -180, max: 180 },
          { name: 'color', label: 'Color', type: 'color', value: '#b42318' },
          { name: 'layer', label: 'Place', type: 'select', value: 'over', options: [['over', 'Over the page'], ['under', 'Behind the text']] },
          pages(),
        ],
      },
      {
        id: 'bates', name: 'Bates numbering', about: 'Number pages across several files', action: 'Add numbers', files: 'many',
        fields: [
          { name: 'prefix', label: 'Before the number', type: 'text', value: '', placeholder: 'ABC-' },
          { name: 'suffix', label: 'After the number', type: 'text', value: '' },
          { name: 'start', label: 'First number', type: 'number', value: 1, min: 0, max: 1000000000 },
          { name: 'digits', label: 'Digits', type: 'number', value: 6, min: 1, max: 12 },
          position('bottom-right'), ...look(10),
        ],
      },
      {
        id: 'bookmarks', name: 'Bookmarks', about: 'Write the document outline', action: 'Save bookmarks', prefill: 'bookmarks',
        fields: [{ name: 'lines', label: 'Bookmarks', type: 'textarea', value: '', placeholder: '1 Agreement\n4 Payment\n-5 Late fees',
          help: 'One per line: page number, then the name. Start with - to go one level deeper.' }],
      },
    ],
  },
  {
    name: 'Security',
    tools: [
      {
        id: 'protect', name: 'Protect', about: 'Set a password and permissions', action: 'Protect',
        fields: [
          { name: 'open_password', label: 'Password to open the file', type: 'password', value: '' },
          { name: 'owner_password', label: 'Password to change permissions', type: 'password', value: '' },
          { name: 'allow_print', label: 'Allow printing', type: 'check', value: true },
          { name: 'allow_copy', label: 'Allow copying text', type: 'check', value: true },
          { name: 'allow_edit', label: 'Allow changes', type: 'check', value: true },
        ],
      },
      { id: 'unlock', name: 'Unlock', about: 'Remove a password you know', action: 'Unlock',
        fields: [{ name: 'password', label: 'Password', type: 'password', value: '', required: true }] },
      {
        id: 'flatten', name: 'Flatten', about: 'Make fields and comments permanent', action: 'Flatten',
        fields: [
          { name: 'forms', label: 'Form fields', type: 'check', value: true },
          { name: 'comments', label: 'Comments', type: 'check', value: true },
        ],
      },
      { id: 'remove-comments', name: 'Remove comments', about: 'Delete notes and highlights', action: 'Remove', fields: [] },
      {
        id: 'metadata', name: 'Edit metadata', about: 'Title, author, subject and keywords', action: 'Save', prefill: 'metadata',
        fields: [
          ...(['title', 'author', 'subject', 'keywords'] as const).map((name): Field => ({
            name, label: name[0].toUpperCase() + name.slice(1), type: 'text', value: '', when: (v) => !v.clear })),
          { name: 'creator', label: 'Made with', type: 'text', value: '', when: (v) => !v.clear },
          { name: 'clear', label: 'Remove all metadata', type: 'check', value: false },
        ],
      },
    ],
  },
  {
    name: 'Convert and optimize',
    tools: [
      {
        id: 'compress', name: 'Compress', about: 'Make the file smaller', action: 'Compress',
        fields: [{ name: 'level', label: 'Compression', type: 'select', value: 'medium',
          options: [['low', 'Light: best quality'], ['medium', 'Medium'], ['high', 'Strong: smallest file']] }],
      },
      {
        id: 'images-to-pdf', name: 'Images to PDF', about: 'Turn photos and scans into a PDF', action: 'Create PDF', files: 'images',
        fields: [
          { name: 'size', label: 'Paper', type: 'select', value: 'letter', options: [...SIZES!, ['fit', 'Same as the picture']] },
          mm('margin', 'Margin (mm)', 50),
        ],
      },
      {
        id: 'pdf-to-images', name: 'PDF to images', about: 'Save pages as JPG or PNG', action: 'Convert', grid: 'pick',
        fields: [
          { name: 'format', label: 'Format', type: 'select', value: 'jpg', options: [['jpg', 'JPG'], ['png', 'PNG']] },
          { name: 'dpi', label: 'Quality', type: 'select', value: 150, options: [[72, '72 DPI'], [150, '150 DPI'], [200, '200 DPI'], [300, '300 DPI']] },
          pages(),
        ],
      },
      { id: 'pdf-to-text', name: 'PDF to text', about: 'Save the words as a text file', action: 'Convert', grid: 'pick', fields: [pages()] },
      { id: 'extract-images', name: 'Extract images', about: 'Save the pictures inside a PDF', action: 'Extract', fields: [] },
      { id: 'grayscale', name: 'Grayscale', about: 'Remove all color', action: 'Convert', fields: [] },
      { id: 'repair', name: 'Repair', about: 'Fix a file that will not open', action: 'Repair', fields: [] },
    ],
  },
];

export const TOOLS_BY_ID = new Map(TOOL_GROUPS.flatMap((group) => group.tools).map((tool) => [tool.id, tool]));

/** The options the server gets: visible fields only, numbers as numbers. */
export function optionsOf(tool: Tool, values: Values): Values {
  const out: Values = {};
  tool.fields.forEach((field) => {
    if (field.when && !field.when(values)) return;
    out[field.name] = values[field.name];
  });
  return out;
}

/** "1-3, 5" -> 1-based page numbers that exist; anything unreadable is skipped. */
export function pagesOf(text: string, count: number): Set<number> {
  const found = new Set<number>();
  text.replace(/\s*[-–]\s*/g, '-').split(/[,;\s]+/).forEach((part) => {
    const match = /^(\d+)?(-)?(\d+)?$/.exec(part);
    if (!match || !(match[1] || match[3])) return;
    const first = Number(match[1] ?? 1);
    const last = match[2] ? Number(match[3] ?? count) : first;
    for (let page = Math.max(1, Math.min(first, last)); page <= Math.min(count, Math.max(first, last)); page += 1) found.add(page);
  });
  return found;
}

/** {1,2,3,5} -> "1-3, 5" */
export function rangeText(found: Set<number>): string {
  const sorted = [...found].sort((a, b) => a - b);
  const parts: string[] = [];
  for (let i = 0; i < sorted.length; ) {
    let end = i;
    while (sorted[end + 1] === sorted[end] + 1) end += 1;
    parts.push(end === i ? `${sorted[i]}` : `${sorted[i]}-${sorted[end]}`);
    i = end + 1;
  }
  return parts.join(', ');
}
