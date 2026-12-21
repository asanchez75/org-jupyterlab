/**
 * Org -> HTML for the prose (markdown) cells of Org notebooks.
 *
 * Exposed as an IMarkdownParser, so JupyterLab's own markdown pipeline does
 * the rest: math is protected before parsing and typeset afterwards, the
 * HTML is sanitized (cell content is untrusted), relative links/images are
 * resolved, and headings get anchors and collapse buttons.
 */
import { unified } from 'unified';
import uniorgParse from 'uniorg-parse';
import uniorg2rehype from 'uniorg-rehype';
import rehypeStringify from 'rehype-stringify';
import type { Root, Element, ElementContent } from 'hast';
import type { IEditorLanguageRegistry } from '@jupyterlab/codemirror';

/** Keywords shown prominently; every other #+KEY: line is shown dimmed. */
const PROMINENT = new Set(['TITLE', 'SUBTITLE', 'AUTHOR', 'DATE']);

function el(
  tagName: string,
  className: string[],
  children: ElementContent[]
): Element {
  return { type: 'element', tagName, properties: { className }, children };
}

function text(value: string): ElementContent {
  return { type: 'text', value };
}

/** `file:` links are plain relative paths for JupyterLab's URL resolver. */
function fixFileLinks() {
  const walk = (node: Root | Element) => {
    for (const child of node.children) {
      if (child.type !== 'element') {
        continue;
      }
      const props = child.properties ?? {};
      for (const attr of ['src', 'href']) {
        const v = props[attr];
        if (typeof v === 'string' && v.startsWith('file:')) {
          props[attr] = v.slice('file:'.length);
        }
      }
      walk(child);
    }
  };
  return (tree: Root) => walk(tree);
}

/** ox-html strips the common indentation of a listing. */
function removeCommonIndent(value: string): string {
  const lines = value.split('\n');
  const indents = lines
    .filter(l => l.trim())
    .map(l => (l.match(/^[ \t]*/) as RegExpMatchArray)[0].length);
  const common = indents.length ? Math.min(...indents) : 0;
  return lines.map(l => l.slice(Math.min(common, l.length - l.trimStart().length))).join('\n');
}

/** What the server tells about the src blocks left in a prose cell. */
export interface IListingInfo {
  lang: string;
  args: string;
  inherited?: string;
  not_run?: string;
}

/** The listings of the cell being rendered (rendering is synchronous). */
let listings: IListingInfo[] = [];

/** The server's facts for a src-block node: matched by language and begin-line arguments, in order. */
function takeListing(lang: string, args: string): IListingInfo | undefined {
  const i = listings.findIndex(l => l.lang === lang && l.args === args);
  return i < 0 ? undefined : listings.splice(i, 1)[0];
}

const processor = unified()
  .use(uniorgParse)
  .use(uniorg2rehype, {
    handlers: {
      // ox-html exports example blocks as <pre class="example">; uniorg uses
      // a <div>, which would collapse the block's whitespace.
      'example-block'(org) {
        // Org strips the escape commas of ",*" / ",#+" lines (manual,
        // "Literal Examples"); uniorg does it for src blocks only.
        const value = org.value.replace(/^([ \t]*),(,*(?:\*|#\+))/gm, '$1$2');
        return el('pre', ['example'], [text(value)]);
      },
      // A listing shows its header line (language and header arguments),
      // so it is visible why a block is not a runnable cell (":eval no",
      // ":var"...). The listing itself is what ox-html exports.
      'src-block'(org) {
        const node = org as unknown as {
          language?: string;
          switches?: string | null;
          parameters?: string | null;
          value: string;
          affiliated?: Record<string, string[]>;
        };
        const headers = (node.affiliated?.HEADER ?? []).join(' ');
        const own = [node.switches ?? '', node.parameters ?? '']
          .filter(Boolean)
          .join(' ')
          .split(/\s+/)
          .filter(Boolean)
          .join(' ');
        const info = takeListing(node.language ?? '', own);
        const header = [node.language ?? '', own, headers].filter(Boolean).join(' ');
        const parts = [text(header)];
        if (info?.inherited) {
          parts.push(el('span', ['org-src-inherited'], [text(' · inherited: ' + info.inherited)]));
        }
        if (info?.not_run) {
          parts.push(el('span', ['org-src-notrun'], [text('not run here: ' + info.not_run)]));
        }
        const code = el(
          'code',
          node.language ? [`language-${node.language}`] : [],
          [text(removeCommonIndent(node.value))]
        );
        const pre = el('pre', ['src-block'], [code]);
        return header
          ? el('div', ['org-src-listing'], [el('div', ['org-src-header'], parts), pre])
          : pre;
      },
      keyword(org) {
        const key = org.key.toUpperCase();
        if (key === 'HTML') {
          // raw HTML, as Org export does; sanitized by JupyterLab
          return { type: 'raw', value: org.value } as any;
        }
        if (key === 'TITLE') {
          return el('div', ['org-title'], [text(org.value)]);
        }
        return el(
          'div',
          ['org-keyword', PROMINENT.has(key) ? 'org-prominent' : 'org-dim'],
          [
            el('span', ['org-keyword-key'], [text(key.toLowerCase())]),
            text(' ' + org.value)
          ]
        );
      }
    }
  })
  .use(fixFileLinks)
  .use(rehypeStringify, { allowDangerousHtml: true });

const escapeHtml = (t: string) =>
  t.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

/**
 * Inline Babel syntax that uniorg does not parse, rewritten as Org export
 * snippets: an inline src block (org-element: "src_LANG[ARGS]{BODY}" at a
 * word start, braces balanced, on one line) shows as inline code, like a
 * listing; "{{{results(VALUE)}}}" expands to VALUE, as Babel's results
 * macro does. Text inside blocks is left alone.
 */
export function inlineBabel(source: string): string {
  let block: string | null = null;
  return source
    .split('\n')
    .map(line => {
      const begin = line.match(/^[ \t]*#\+begin_(\S+)/i);
      if (block) {
        if (new RegExp(`^[ \\t]*#\\+end_${block}[ \\t]*$`, 'i').test(line)) {
          block = null;
        }
        return line;
      }
      if (begin) {
        block = begin[1].replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        return line;
      }
      return inlineSrc(line).replace(/\{\{\{results\((.*?)\)\}\}\}/g, '$1');
    })
    .join('\n');
}

function inlineSrc(line: string): string {
  const re = /(^|[^\w])src_([^ \t\n[{]+)(\[([^\]\n]*)\])?\{/g;
  let out = '';
  let last = 0;
  let m: RegExpExecArray | null;
  while ((m = re.exec(line))) {
    const open = re.lastIndex - 1;
    let depth = 0;
    let close = -1;
    for (let i = open; i < line.length; i++) {
      if (line[i] === '{') {
        depth++;
      } else if (line[i] === '}' && --depth === 0) {
        close = i;
        break;
      }
    }
    if (close < 0) {
      continue; // unbalanced: not an inline src block
    }
    const lang = m[2];
    const args = m[4] ? ` ${m[4]}` : '';
    const body = line.slice(open + 1, close);
    const code =
      `<code class="org-inline-src" title="${escapeHtml(lang + args)}">` +
      `${escapeHtml(body).replace(/@@/g, '&#64;&#64;')}</code>`;
    out += line.slice(last, m.index) + m[1] + `@@html:${code}@@`;
    last = close + 1;
    re.lastIndex = close + 1;
  }
  return out + line.slice(last);
}

/** Convert Org text to (unsanitized) HTML. */
export function orgToHtml(source: string): string {
  return String(processor.processSync(inlineBabel(source)));
}

/** Org headlines (`* Title`, `** TODO Sub :tag:`) with their 0-based line. */
export function orgHeadingTokens(source: string): { line: number; raw: string }[] {
  const tokens: { line: number; raw: string }[] = [];
  let inBlock = false;
  source.split('\n').forEach((raw, line) => {
    if (/^[ \t]*#\+begin_/i.test(raw)) {
      inBlock = true;
    } else if (/^[ \t]*#\+end_/i.test(raw)) {
      inBlock = false;
    } else if (!inBlock && /^\*+[ \t]/.test(raw)) {
      tokens.push({ line, raw });
    }
  });
  return tokens;
}

/**
 * Syntax-highlight src-block listings (<pre class="src-block"><code
 * class="language-x">) with JupyterLab's own highlighter, as Org export
 * fontifies them. Languages it does not know stay plain.
 */
async function highlightListings(
  html: string,
  languages: IEditorLanguageRegistry
): Promise<string> {
  if (!html.includes('language-')) {
    return html;
  }
  const doc = new DOMParser().parseFromString(html, 'text/html');
  const codes = doc.querySelectorAll<HTMLElement>('pre.src-block > code[class^="language-"]');
  for (const code of Array.from(codes)) {
    const name = code.className.replace(/^language-/, '').replace(/^jupyter-/, '');
    const spec = languages.findBest(name, false);
    if (!spec) {
      continue;
    }
    const target = document.createElement('code');
    target.className = code.className;
    await languages.highlight(code.textContent ?? '', spec, target);
    code.replaceWith(target);
  }
  return doc.body.innerHTML;
}

/**
 * Drop-in replacement for JupyterLab's markdown parser: `render` draws the
 * cell, `getHeadingTokens` feeds heading collapse and the table of contents.
 */
export function createOrgParser(
  languages: IEditorLanguageRegistry | null,
  cellListings: () => IListingInfo[] = () => []
) {
  return {
    render: async (source: string): Promise<string> => {
      listings = [...(cellListings() ?? [])];
      let html: string;
      try {
        html = orgToHtml(source);
      } finally {
        listings = [];
      }
      return languages ? highlightListings(html, languages) : html;
    },
    getHeadingTokens: async (source: string) => orgHeadingTokens(source)
  };
}
