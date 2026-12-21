/**
 * Org syntax highlighting for CodeMirror 6 (line-based stream tokenizer).
 *
 * It emits standard @lezer/highlight tags only, so the colours come from
 * the active JupyterLab theme. Not a full Org parser: the aim is that the
 * structure is readable while editing (headlines, TODO keywords, tags,
 * keywords, blocks, drawers, tables, lists, emphasis, links, timestamps,
 * LaTeX).
 */
import {
  LanguageSupport,
  StreamLanguage,
  StringStream
} from '@codemirror/language';
import { tags as t } from '@lezer/highlight';
import type { StreamParser } from '@codemirror/language';
import { python } from '@codemirror/legacy-modes/mode/python';
import { shell } from '@codemirror/legacy-modes/mode/shell';
import { r } from '@codemirror/legacy-modes/mode/r';
import { julia } from '@codemirror/legacy-modes/mode/julia';
import { standardSQL } from '@codemirror/legacy-modes/mode/sql';
import { javascript } from '@codemirror/legacy-modes/mode/javascript';
import { commonLisp } from '@codemirror/legacy-modes/mode/commonlisp';
import { c, cpp, java } from '@codemirror/legacy-modes/mode/clike';
import { yaml } from '@codemirror/legacy-modes/mode/yaml';

/** Minimal Markdown tokenizer for `#+begin_src markdown` bodies. */
interface IMarkdownState {
  fence: boolean;
}
const markdown: StreamParser<IMarkdownState> = {
  name: 'markdown',
  startState: () => ({ fence: false }),
  token(stream, state) {
    if (stream.sol()) {
      if (stream.match(/^\s*(```|~~~)/)) {
        state.fence = !state.fence;
        stream.skipToEnd();
        return 'meta';
      }
      if (state.fence) {
        stream.skipToEnd();
        return 'verbatim';
      }
      if (stream.match(/^#{1,6}\s.*$/)) {
        return 'heading';
      }
      if (stream.match(/^\s*>/)) {
        stream.skipToEnd();
        return 'quote';
      }
      if (stream.match(/^\s*([-*+]|\d+[.)])(?=\s)/)) {
        return 'bullet';
      }
    }
    if (stream.match(/^`[^`]+`/)) {
      return 'verbatim';
    }
    if (stream.match(/^(\*\*|__)(?=\S)[^\n]*?\S\1/)) {
      return 'strong';
    }
    if (stream.match(/^(\*|_)(?=[^\s*_])[^\n*_]*?[^\s*_]\1/)) {
      return 'emphasis';
    }
    if (stream.match(/^!?\[[^\]]*\]\([^)]*\)/) || stream.match(/^https?:\/\/\S+/)) {
      return 'link';
    }
    if (!stream.eatWhile(/[^`*_![h]/)) {
      stream.next();
    }
    return null;
  }
};

/**
 * Languages highlighted inside `#+begin_src <lang>` blocks (Org language
 * names; a `jupyter-` prefix, as used by emacs-jupyter, is ignored).
 */
const SRC_MODES: Record<string, StreamParser<any>> = {
  python,
  ipython: python,
  sh: shell,
  bash: shell,
  shell,
  zsh: shell,
  r,
  julia,
  sql: standardSQL,
  sqlite: standardSQL,
  js: javascript,
  javascript,
  'emacs-lisp': commonLisp,
  elisp: commonLisp,
  lisp: commonLisp,
  c,
  'c++': cpp,
  cpp,
  java,
  yaml,
  markdown,
  md: markdown,
  gfm: markdown
};

export function srcMode(lang: string | undefined): StreamParser<any> | undefined {
  return lang ? SRC_MODES[lang.toLowerCase().replace(/^jupyter-/, '')] : undefined;
}

/** Same copy StreamLanguage uses by default: arrays one level deep. */
function copyInner(mode: StreamParser<any>, state: any): any {
  if (mode.copyState) {
    return mode.copyState(state);
  }
  if (typeof state !== 'object' || state === null) {
    return state;
  }
  const out: any = {};
  for (const key in state) {
    const v = state[key];
    out[key] = Array.isArray(v) ? v.slice() : v;
  }
  return out;
}

interface IState {
  block: string | null; // type of the #+begin_ block we are inside
  lang: string | null; // src language with a highlighter, if any
  inner: any; // that highlighter's state
  headline: number; // level of the headline on this line, 0 if none
  drawer: boolean;
}

const VERBATIM_BLOCKS = new Set(['src', 'example', 'export', 'verse']);
const TODO = /^(TODO|NEXT|WAIT|WAITING|HOLD|DONE|CANCELLED|CANCELED)\b/;
const PRE = /[\s\-({'"]/;
// emphasis: marker, non-space, ..., non-space, marker, then border
const EMPHASIS: [string, string][] = [
  ['*', 'strong'],
  ['/', 'emphasis'],
  ['_', 'underline'],
  ['+', 'strikethrough'],
  ['=', 'verbatim'],
  ['~', 'verbatim']
];

function emphasisRe(marker: string): RegExp {
  const m = '\\' + marker;
  return new RegExp(`^${m}(?=\\S)(?:[^${m}\\n]*?\\S)?${m}(?=[\\s.,;:!?'")\\]}\\-]|$)`);
}
const EMPHASIS_RE = EMPHASIS.map(([m, style]) => [emphasisRe(m), style] as const);

function inline(stream: StringStream, state: IState): string | null {
  const prev = stream.pos === 0 ? ' ' : stream.string.charAt(stream.pos - 1);

  if (stream.match(/^\[\[[^\]]+\](?:\[[^\]]*\])?\]/)) {
    return 'link';
  }
  if (stream.match(/^[<[]\d{4}-\d{2}-\d{2}[^>\]\n]*[>\]]/)) {
    return 'timestamp';
  }
  if (stream.match(/^\\\(.*?\\\)/) || stream.match(/^\$[^$\s](?:[^$]*?[^$\s])?\$/)) {
    return 'latex';
  }
  if (PRE.test(prev) || stream.pos === 0) {
    for (const [re, style] of EMPHASIS_RE) {
      if (stream.match(re)) {
        return style;
      }
    }
  }
  if (state.headline && stream.match(/^:[\w@#%:]+:\s*$/)) {
    return 'tag';
  }
  // plain text: consume up to the next character that may start markup
  if (!stream.eatWhile(/[^*/_+=~[<$\\:]/)) {
    stream.next();
  }
  return state.headline ? `heading${Math.min(state.headline, 6)}` : null;
}

export const orgStream = StreamLanguage.define<IState>({
  name: 'org',
  startState: () => ({ block: null, lang: null, inner: null, headline: 0, drawer: false }),
  copyState: s => {
    const mode = s.lang ? srcMode(s.lang) : undefined;
    return { ...s, inner: mode ? copyInner(mode, s.inner) : null };
  },

  blankLine(state, indentUnit) {
    const mode = state.lang ? srcMode(state.lang) : undefined;
    mode?.blankLine?.(state.inner, indentUnit);
  },

  token(stream, state) {
    if (stream.sol()) {
      state.headline = 0;
    }
    if (state.block) {
      if (stream.sol() && stream.match(/^\s*#\+end_\w+/i)) {
        stream.skipToEnd();
        state.block = state.lang = state.inner = null;
        return 'meta';
      }
      const mode = state.lang ? srcMode(state.lang) : undefined;
      if (mode) {
        // Org escapes "*" and "#+" lines in blocks with a comma: show it as meta
        if (stream.sol() && stream.match(/^\s*,(?=,*(\*|#\+))/)) {
          return 'meta';
        }
        const start = stream.pos;
        const style = mode.token(stream, state.inner);
        if (stream.pos === start) {
          stream.next(); // never stall on a misbehaving mode
        }
        return style ?? null;
      }
      if (VERBATIM_BLOCKS.has(state.block)) {
        stream.skipToEnd();
        return 'verbatim';
      }
    }
    if (stream.sol()) {
      const begin = stream.match(/^\s*#\+begin_(\w+)(?:[ \t]+([^ \t]+))?/i) as RegExpMatchArray | null;
      if (begin) {
        state.block = begin[1].toLowerCase();
        const mode = state.block === 'src' ? srcMode(begin[2]) : undefined;
        if (mode) {
          state.lang = begin[2];
          state.inner = mode.startState ? mode.startState(4) : null;
        }
        stream.skipToEnd();
        return 'meta';
      }
      const headline = stream.match(/^(\*+)(?=\s)/) as RegExpMatchArray | null;
      if (headline) {
        state.headline = headline[1].length;
        stream.eatSpace();
        if (stream.match(TODO)) {
          return /^(DONE|CANCEL)/.test(stream.current()) ? 'done' : 'todo';
        }
        return `heading${Math.min(state.headline, 6)}`;
      }
      if (stream.match(/^\s*#\+\w+(\[[^\]]*\])?:/)) {
        const key = stream.current().trim().toLowerCase();
        if (key === '#+title:') {
          state.headline = 1; // render the value like a title
        }
        return 'meta';
      }
      if (stream.match(/^\s*#(\s|$)/)) {
        stream.skipToEnd();
        return 'comment';
      }
      if (stream.match(/^\s*:end:\s*$/i)) {
        state.drawer = false;
        return 'meta';
      }
      if (stream.match(/^\s*:[\w-]+:\s*$/)) {
        state.drawer = true;
        return 'meta';
      }
      if (state.drawer && stream.match(/^\s*:[\w-]+\+?:/)) {
        return 'property';
      }
      if (stream.match(/^\s*:(\s|$)/)) {
        stream.skipToEnd();
        return 'verbatim';
      }
      if (stream.match(/^\s*(SCHEDULED|DEADLINE|CLOSED):/)) {
        return 'keyword';
      }
      if (stream.match(/^\s*([-+]|\d+[.)])(?=\s)/) || stream.match(/^\s+\*(?=\s)/)) {
        stream.eatSpace();
        stream.match(/^\[[ X-]\]/);
        return 'bullet';
      }
    }
    if (stream.peek() === '|' && /^\s*\|/.test(stream.string)) {
      stream.next();
      stream.match(/^[-+|]+$/); // a whole |---+---| rule line
      return 'tableRule';
    }
    return inline(stream, state);
  },

  tokenTable: {
    heading1: t.heading1,
    heading2: t.heading2,
    heading3: t.heading3,
    heading4: t.heading4,
    heading5: t.heading5,
    heading6: t.heading6,
    todo: t.keyword,
    done: t.bool,
    tag: t.labelName,
    meta: t.meta,
    keyword: t.keyword,
    comment: t.comment,
    property: t.propertyName,
    verbatim: t.monospace,
    bullet: t.atom,
    tableRule: t.punctuation,
    quote: t.quote,
    link: t.link,
    timestamp: t.number,
    latex: t.special(t.string),
    strong: t.strong,
    emphasis: t.emphasis,
    underline: t.emphasis,
    strikethrough: t.strikethrough
  },
  languageData: {
    commentTokens: { line: '#' }
  }
});

export const ORG_MIME = 'text/x-org';
export const orgLanguageSupport = new LanguageSupport(orgStream);
