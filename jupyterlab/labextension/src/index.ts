/**
 * Make JupyterLab open `.org` files with the notebook editor.
 *
 * All the Org parsing happens on the server (jupyter_org.OrgContentsManager);
 * this plugin only declares an "org-notebook" file type whose content is
 * fetched as a notebook, and a notebook widget factory that is the default
 * viewer for it. "Open With > Editor" still gives the raw Org text.
 */
import {
  JupyterFrontEnd,
  JupyterFrontEndPlugin
} from '@jupyterlab/application';
import {
  createToolbarFactory,
  IToolbarWidgetRegistry
} from '@jupyterlab/apputils';
import { IEditorServices } from '@jupyterlab/codeeditor';
import * as nbformat from '@jupyterlab/nbformat';
import {
  INotebookModel,
  INotebookTracker,
  INotebookWidgetFactory,
  Notebook,
  NotebookPanel,
  NotebookTracker,
  NotebookWidgetFactory,
  ToolbarItems
} from '@jupyterlab/notebook';
import {
  IRenderMimeRegistry,
  RenderedHTMLCommon,
  renderHTML
} from '@jupyterlab/rendermime';
import { IRenderMime } from '@jupyterlab/rendermime-interfaces';
import { CodeCell, MarkdownCell, RawCell } from '@jupyterlab/cells';
import { createOrgParser, IListingInfo, orgToHtml } from './org';
import { ORG_MIME, orgLanguageSupport } from './orgmode';
import { IEditorLanguageRegistry } from '@jupyterlab/codemirror';
import { ISettingRegistry } from '@jupyterlab/settingregistry';
import {
  ITranslator,
  nullTranslator,
  TranslationBundle
} from '@jupyterlab/translation';
import { Widget } from '@lumino/widgets';

const FILE_TYPE = 'org-notebook';

/** Mime type of Org results (tables, lists...): see jupyter_org.orgnb. */
const ORG_OUTPUT_MIME = 'text/org';

/**
 * Renders a `text/org` output (an Org results element, or a kernel's
 * `display({"text/org": ...}, raw=True)`) as Org export would, e.g. an
 * Org table as an HTML table. Untrusted outputs are sanitized, as for
 * HTML and Markdown outputs.
 */
class RenderedOrg extends RenderedHTMLCommon {
  constructor(options: IRenderMime.IRendererOptions) {
    super(options);
    this.addClass('jp-RenderedOrg');
  }

  render(model: IRenderMime.IMimeModel): Promise<void> {
    return renderHTML({
      host: this.node,
      source: orgToHtml(String(model.data[this.mimeType] ?? '')),
      trusted: model.trusted,
      resolver: this.resolver,
      sanitizer: this.sanitizer,
      linkHandler: this.linkHandler,
      shouldTypeset: this.isAttached,
      latexTypesetter: this.latexTypesetter,
      translator: this.translator
    });
  }
}

const orgRendererFactory: IRenderMime.IRendererFactory = {
  safe: true, // the HTML is sanitized unless the output is trusted
  mimeTypes: [ORG_OUTPUT_MIME],
  defaultRank: 60, // ahead of text/plain (120), which Org results also carry
  createRenderer: options => new RenderedOrg(options)
};

/**
 * Builds Org notebook cells. Identical to the stock factory except that
 * prose (markdown) cells get a rendermime registry whose markdown parser
 * is the Org parser. Code-cell outputs keep the stock registry (plus a
 * `text/org` renderer), so a `text/markdown` output from the kernel is
 * still rendered as Markdown.
 */
interface IOrgCellMeta {
  kind?: string;
  begin?: string;
  affiliated?: string[];
  inherited?: string;
  listings?: IListingInfo[];
}

/**
 * The header line of a code cell, which Jupyter hides: the block's name,
 * its own header arguments (begin line and #+header:) and what it
 * inherits from properties and #+PROPERTY lines.
 */
function codeHeader(org: IOrgCellMeta | undefined): string {
  if (!org) {
    return '';
  }
  const name = (org.affiliated ?? [])
    .map(l => l.match(/^[ \t]*#\+name:[ \t]*(.*)$/i)?.[1])
    .find(Boolean);
  const own = [
    (org.begin ?? '').replace(/^[ \t]*#\+begin_src[ \t]+\S+[ \t]*/i, ''),
    ...(org.affiliated ?? []).map(l => l.match(/^[ \t]*#\+headers?:[ \t]*(.*)$/i)?.[1] ?? '')
  ]
    .join(' ')
    .split(/\s+/)
    .filter(Boolean)
    .join(' ');
  return [name ? `#+name: ${name}` : '', own, org.inherited ? `inherited: ${org.inherited}` : '']
    .filter(Boolean)
    .join('  ·  ');
}

class OrgContentFactory extends NotebookPanel.ContentFactory {
  constructor(
    options: Notebook.ContentFactory.IOptions,
    private readonly _orgRendermime: (
      base: IRenderMimeRegistry,
      listings: () => IListingInfo[]
    ) => IRenderMimeRegistry
  ) {
    super(options);
  }

  createCodeCell(options: CodeCell.IOptions): CodeCell {
    const cell = super.createCodeCell(options);
    const show = () => {
      const header = codeHeader(cell.model.getMetadata('org') as IOrgCellMeta);
      if (header) {
        cell.node.dataset.orgHeader = header;
      } else {
        delete cell.node.dataset.orgHeader;
      }
    };
    show();
    cell.model.metadataChanged.connect(show);
    return cell;
  }

  createMarkdownCell(options: MarkdownCell.IOptions): MarkdownCell {
    const org = options.model.getMetadata('org') as { kind?: string } | undefined;
    if (org?.kind === 'markdown-src') {
      // A `#+begin_src markdown` block: real Markdown, rendered and edited
      // as Markdown (stock renderer and highlighter); the server keeps the
      // #+begin_src/#+end_src lines out of the cell and restores them.
      const cell = super.createMarkdownCell(options);
      cell.addClass('jp-OrgMarkdownBlock');
      return cell;
    }
    // Each prose cell renders with its own facts about the src blocks it
    // holds (inherited arguments, why a block does not run). It is based on
    // the notebook's registry, whose resolver finds local images and links.
    const model = options.model;
    const cell = super.createMarkdownCell({
      ...options,
      rendermime: this._orgRendermime(
        options.rendermime,
        () => (model.getMetadata('org') as IOrgCellMeta | undefined)?.listings ?? []
      )
    });
    // Edit prose cells with Org highlighting. The cell model's mimeType
    // only drives the editor; it is not saved to the file.
    cell.model.mimeType = ORG_MIME;
    return cell;
  }

  createRawCell(options: RawCell.IOptions): RawCell {
    // Raw cells of Org notebooks hold verbatim src blocks in other
    // languages (sh, R...): highlight them as Org, with the nested language.
    const cell = super.createRawCell(options);
    cell.model.mimeType = ORG_MIME;
    return cell;
  }
}
const FACTORY = 'Org Notebook';

/**
 * What saving an Org notebook persists: what the Org file stores (cells'
 * type, text, Org metadata and outputs without execution counts, and the
 * notebook's Org metadata) and whether its code cells are trusted, which the
 * server records by signing the file (jupyter_org.manager). Kernel metadata
 * (kernelspec, language_info), cell ids and execution counts are not
 * written to Org.
 */
function orgFingerprint(model: INotebookModel): string {
  const nb = model.toJSON() as nbformat.INotebookContent;
  const outputs = (cell: nbformat.ICell) =>
    ((cell as nbformat.ICodeCell).outputs ?? []).map(o => {
      const { execution_count, metadata, ...rest } = o as any;
      return rest;
    });
  return JSON.stringify({
    org: (nb.metadata as any)?.org ?? null,
    cells: nb.cells.map(c => [
      c.cell_type,
      c.source,
      (c.metadata as any)?.org ?? null,
      outputs(c),
      c.cell_type === 'code' && !!(c.metadata as any)?.trusted
    ])
  });
}

/**
 * JupyterLab marks a notebook unsaved when a kernel connects, because it
 * writes the kernel's metadata into it. An Org file never stores that, so
 * for an Org notebook the change is not an edit: keep the notebook clean
 * unless what Org stores differs from what was last loaded or saved.
 * (Otherwise autosave rewrites untouched files.)
 */
function dirtyOnlyWhenOrgChanges(panel: NotebookPanel): void {
  const { context } = panel;
  const model = context.model;
  let saved = orgFingerprint(model);
  const remember = () => {
    saved = orgFingerprint(model);
  };
  context.saveState.connect((_, state) => {
    if (state === 'completed') {
      remember();
    }
  });
  context.fileChanged.connect(remember); // reverted or reloaded from disk
  model.stateChanged.connect((_, change) => {
    if (change.name === 'dirty' && change.newValue && orgFingerprint(model) === saved) {
      model.dirty = false;
    }
  });
}

/** A translator whose bundles return ``labels[msgid]`` for those msgids. */
function relabel(translator: ITranslator, labels: Record<string, string>): ITranslator {
  return {
    languageCode: translator.languageCode,
    load(domain: string): TranslationBundle {
      const bundle = translator.load(domain);
      const wrapped = Object.create(bundle) as TranslationBundle;
      wrapped.__ = (msgid: string, ...args: any[]) =>
        labels[msgid] ?? bundle.__(msgid, ...args);
      return wrapped;
    }
  };
}

const plugin: JupyterFrontEndPlugin<void> = {
  id: 'jupyter-org:plugin',
  description: 'Open Org files as notebooks.',
  autoStart: true,
  requires: [
    INotebookWidgetFactory,
    INotebookTracker,
    IRenderMimeRegistry,
    IEditorServices
  ],
  optional: [
    IToolbarWidgetRegistry,
    ISettingRegistry,
    ITranslator,
    IEditorLanguageRegistry
  ],
  activate: (
    app: JupyterFrontEnd,
    notebookFactory: NotebookWidgetFactory.IFactory,
    tracker: INotebookTracker,
    rendermime: IRenderMimeRegistry,
    editorServices: IEditorServices,
    toolbarRegistry: IToolbarWidgetRegistry | null,
    settingRegistry: ISettingRegistry | null,
    translator: ITranslator | null,
    languages: IEditorLanguageRegistry | null
  ) => {
    translator = translator ?? nullTranslator;
    // Org results in code-cell outputs (`text/org`), in any notebook.
    if (!rendermime.mimeTypes.includes(ORG_OUTPUT_MIME)) {
      rendermime.addFactory(orgRendererFactory);
    }
    // Org highlighting, for prose cells and for .org files in the text editor.
    languages?.addLanguage({
      name: 'org',
      displayName: 'Org',
      mime: ORG_MIME,
      extensions: ['org'],
      support: orgLanguageSupport
    });
    app.docRegistry.addFileType({
      name: FILE_TYPE,
      displayName: 'Org notebook',
      extensions: ['.org'],
      mimeTypes: ['text/x-org'],
      contentType: 'notebook',
      fileFormat: 'json',
      icon: app.docRegistry.getFileType('notebook')?.icon
    });

    const toolbarFactory =
      toolbarRegistry && settingRegistry
        ? createToolbarFactory(
            toolbarRegistry,
            settingRegistry,
            'Notebook', // reuse the regular notebook toolbar items
            '@jupyterlab/notebook-extension:panel',
            translator
          )
        : undefined;

    // Prose cells hold Org, so the cell-type menu calls them "Org", not
    // "Markdown" (JupyterLab's own switcher, with that one label changed).
    const orgTranslator = relabel(translator, { Markdown: 'Org' });
    const notebookToolbar = toolbarFactory;
    const orgToolbarFactory = notebookToolbar
      ? (panel: Widget) => {
          const items = notebookToolbar(panel);
          const ours = new WeakSet<Widget>();
          const swap = () => {
            for (let i = 0; i < items.length; i++) {
              const item = items.get(i);
              if (item.name === 'cellType' && !ours.has(item.widget)) {
                const widget = ToolbarItems.createCellTypeItem(
                  panel as NotebookPanel,
                  orgTranslator
                );
                ours.add(widget);
                items.set(i, { name: 'cellType', widget });
                item.widget.dispose();
              }
            }
          };
          swap();
          items.changed.connect(swap);
          return items;
        }
      : undefined;

    const contentFactory = new OrgContentFactory(
      { editorFactory: editorServices.factoryService.newInlineEditor },
      (base, listings) =>
        base.clone({ markdownParser: createOrgParser(languages, listings) })
    );

    const factory = new NotebookWidgetFactory({
      name: FACTORY,
      label: FACTORY,
      fileTypes: [FILE_TYPE],
      defaultFor: [FILE_TYPE],
      modelName: 'notebook',
      preferKernel: true,
      canStartKernel: true,
      rendermime,
      contentFactory,
      editorConfig: notebookFactory.editorConfig,
      notebookConfig: notebookFactory.notebookConfig,
      mimeTypeService: editorServices.mimeTypeService,
      toolbarFactory: orgToolbarFactory,
      translator
    });
    app.docRegistry.addWidgetFactory(factory);

    // Register panels with the notebook tracker so that every notebook
    // command (run cell, restart kernel, shortcuts...) applies to them.
    factory.widgetCreated.connect((_, panel) => {
      void (tracker as NotebookTracker).add(panel);
      void panel.context.ready.then(() => dirtyOnlyWhenOrgChanges(panel));
    });

    // The notebook tracker saves every panel it holds in the workspace with
    // the stock factory name ("Notebook" is hard-coded in
    // @jupyterlab/notebook-extension), so a page reload reopens .org files in
    // the stock viewer, which renders Org prose as Markdown. The registry
    // never offers that viewer for .org files (it is not registered for this
    // file type), so a stock panel on an .org path can only come from layout
    // restore: replace it with the Org viewer.
    notebookFactory.widgetCreated.connect((_, stock) => {
      const path = stock.context.path;
      const isOrg = app.docRegistry
        .getFileTypesForPath(path)
        .some(ft => ft.name === FILE_TYPE);
      if (!isOrg) {
        return;
      }
      void app.commands
        .execute('docmanager:open', { path, factory: FACTORY })
        .then((org: NotebookPanel | undefined) => {
          stock.dispose();
          // Disposing the stock panel removes the workspace entry it shared
          // with the Org panel (both are keyed by path); write it back.
          if (org) {
            void (tracker as NotebookTracker).save(org);
          }
        });
    });
  }
};

export default plugin;
