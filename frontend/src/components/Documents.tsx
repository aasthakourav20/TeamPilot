import { memo, useRef, useState } from "react";
import { api } from "../lib/api";
import { formatBytes, plural, relativeTime } from "../lib/format";
import type { Doc } from "../lib/types";
import { useToast } from "./Toast";

/** File types offered in the file picker. */
const ACCEPT = ".pdf,.txt,.md,.markdown";

interface Props {
  docs: Doc[] | null;
  error: string | null;
  onChanged: () => void;
}

/** Status label for a document. While processing, a progress bar shows passages embedded so far. */
function Status({ doc }: { doc: Doc }) {
  if (doc.status === "processing") {
    const total = doc.num_chunks ?? 0;
    const pct = total ? Math.round((doc.chunks_embedded / total) * 100) : 0;
    return (
      <span className="status status-processing">
        Processing{total ? `, ${doc.chunks_embedded} of ${total} passages` : ""}
        <span className="bar" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
          <span style={{ width: `${Math.max(pct, 4)}%` }} />
        </span>
      </span>
    );
  }
  const label = { uploaded: "Waiting to be processed", ready: "Ready", failed: "Failed" }[doc.status];
  return <span className={`status status-${doc.status}`}>{label}</span>;
}

/** One document with its details. Failed ones can be retried; delete asks for confirmation first. */
function DocRow({ doc, onChanged }: { doc: Doc; onChanged: () => void }) {
  const toast = useToast();
  const [confirming, setConfirming] = useState(false);
  const meta = [formatBytes(doc.size_bytes), doc.pages ? plural(doc.pages, "page") : null,
    doc.status === "ready" ? plural(doc.num_chunks ?? 0, "passage") : null].filter(Boolean).join(", ");

  // Run an API call, toast success or the error, then reload the list either way.
  async function run(fn: () => Promise<unknown>, done: string) {
    try {
      await fn();
      toast(done);
    } catch (e) {
      toast((e as Error).message, "error");
    }
    onChanged();
  }

  return (
    <li className="doc">
      <div className="doc-main">
        <a className="doc-title" href={api.fileUrl(doc.id)} target="_blank" rel="noreferrer">{doc.title}</a>
        <p className="doc-meta">{doc.filename}{meta && `, ${meta}`}, added {relativeTime(doc.uploaded_at)}</p>
        <Status doc={doc} />
        {doc.status === "failed" && doc.error && <p className="doc-error">{doc.error}</p>}
      </div>
      <div className="doc-actions">
        {doc.status === "failed" && (
          <button className="btn btn-small" onClick={() => run(() => api.reprocess(doc.id), `Processing ${doc.title} again.`)}>
            Try again
          </button>
        )}
        {confirming ? (
          <>
            <button className="btn btn-small btn-reject" onClick={() => run(() => api.deleteDocument(doc.id), `Deleted ${doc.title}.`)}>
              Delete
            </button>
            <button className="btn btn-small btn-quiet" onClick={() => setConfirming(false)}>Keep</button>
          </>
        ) : (
          <button className="btn btn-small btn-quiet" aria-label={`Delete ${doc.title}`} onClick={() => setConfirming(true)}>
            Delete
          </button>
        )}
      </div>
    </li>
  );
}

/**
 * Documents panel: drag-and-drop or choose files to upload (sent one at a time),
 * then a list with each document's processing status.
 */
export const Documents = memo(function Documents({ docs, error, onChanged }: Props) {
  const toast = useToast();
  const input = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [uploading, setUploading] = useState(0);

  async function upload(files: FileList | File[]) {
    const list = [...files];
    setUploading((n) => n + list.length);
    for (const f of list) {
      try {
        const r = await api.upload(f);
        toast(r.duplicate ? `${f.name} is already in the library.` : `Uploaded ${f.name}. Processing starts in a moment.`);
      } catch (e) {
        toast(`${f.name}: ${(e as Error).message}`, "error");
      }
      setUploading((n) => n - 1);
      onChanged();
    }
  }

  return (
    <div className="docs">
      <div
        className={`drop${dragging ? " drop-active" : ""}`}
        onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => { e.preventDefault(); setDragging(false); upload(e.dataTransfer.files); }}
      >
        <p>Drop PDF, text or Markdown files here, up to 25 MB each.</p>
        <button className="btn" onClick={() => input.current?.click()} disabled={uploading > 0}>
          {uploading > 0 ? `Uploading ${plural(uploading, "file")}…` : "Choose files"}
        </button>
        <input ref={input} type="file" accept={ACCEPT} multiple hidden
          onChange={(e) => { if (e.target.files) upload(e.target.files); e.target.value = ""; }} />
      </div>
      {error && <div className="panel-msg">Couldn't load documents: {error}</div>}
      {!error && !docs && <div className="panel-msg">Loading documents…</div>}
      {docs && docs.length === 0 && (
        <div className="panel-msg">No documents yet. Upload policies or manuals and the assistant will answer from them, with sources.</div>
      )}
      {docs && docs.length > 0 && <ul className="doc-list">{docs.map((d) => <DocRow key={d.id} doc={d} onChanged={onChanged} />)}</ul>}
    </div>
  );
});
