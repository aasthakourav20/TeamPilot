// A small, safe Markdown renderer for model answers: paragraphs, bullet and numbered
// lists, simple tables, headings, **bold**, `code` and citation markers like [2].
// It builds React elements directly (no HTML strings), so model output can't inject markup.

import { Fragment, type ReactNode } from "react";
import type { Citation } from "./types";

/** Draws one citation marker; the caller supplies the component. */
type CiteRenderer = (c: Citation) => ReactNode;

/**
 * Matches **bold**, `code`, and runs of citation markers like [1][2]. The capture
 * group makes split() keep these pieces in its output.
 */
const INLINE = /(\*\*[^*]+\*\*|`[^`]+`|\[\d+\](?:\[\d+\])*)/g;

/**
 * Render inline text: bold, code, and [n] citation markers. A marker run whose numbers
 * are not all known citations stays as plain text.
 */
function inline(text: string, cites: Map<number, Citation>, renderCite: CiteRenderer): ReactNode[] {
  return text.split(INLINE).filter(Boolean).map((part, i) => {
    if (part.startsWith("**") && part.endsWith("**")) return <strong key={i}>{part.slice(2, -2)}</strong>;
    if (part.startsWith("`") && part.endsWith("`")) return <code key={i}>{part.slice(1, -1)}</code>;
    const nums = part.match(/^\[\d+\]/) ? [...part.matchAll(/\[(\d+)\]/g)].map((m) => Number(m[1])) : null;
    if (nums && nums.every((n) => cites.has(n))) {
      return <Fragment key={i}>{nums.map((n) => <Fragment key={n}>{renderCite(cites.get(n)!)}</Fragment>)}</Fragment>;
    }
    return <Fragment key={i}>{part}</Fragment>;
  });
}

/** Start of a list item: "- ", "* " or "• " (BULLET), "1. " or "1) " (NUMBERED). */
const BULLET = /^\s*[-*•]\s+/;
const NUMBERED = /^\s*\d+[.)]\s+/;

/** Turn an answer's Markdown into React elements; citation markers are drawn with `renderCite`. */
export function renderMarkdown(text: string, citations: Citation[], renderCite: CiteRenderer): ReactNode {
  const cites = new Map(citations.map((c) => [c.n, c]));
  const lines = text.replace(/\r\n/g, "\n").split("\n");
  const out: ReactNode[] = [];
  let para: string[] = [];
  // Plain lines collect into one paragraph until a blank line or another block starts.
  const flush = () => {
    if (para.length) out.push(<p key={out.length}>{inline(para.join(" "), cites, renderCite)}</p>);
    para = [];
  };

  for (let i = 0; i < lines.length; ) {
    const line = lines[i]!;
    if (!line.trim()) { flush(); i++; continue; }

    // Table: consecutive lines starting with "|". The "---" separator row is dropped;
    // the first row becomes the header.
    if (line.trim().startsWith("|")) {
      flush();
      const rows: string[][] = [];
      while (i < lines.length && lines[i]!.trim().startsWith("|")) {
        const cells = lines[i]!.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
        if (!cells.every((c) => /^:?-{2,}:?$/.test(c))) rows.push(cells);
        i++;
      }
      const [head, ...body] = rows;
      out.push(
        <div className="md-table" key={out.length}>
          <table>
            {head && <thead><tr>{head.map((c, j) => <th key={j}>{inline(c, cites, renderCite)}</th>)}</tr></thead>}
            <tbody>{body.map((r, k) => <tr key={k}>{r.map((c, j) => <td key={j}>{inline(c, cites, renderCite)}</td>)}</tr>)}</tbody>
          </table>
        </div>,
      );
      continue;
    }

    // List: consecutive items of one kind; a line indented 2+ spaces continues the previous item.
    const listRe = BULLET.test(line) ? BULLET : NUMBERED.test(line) ? NUMBERED : null;
    if (listRe) {
      flush();
      const items: string[] = [];
      while (i < lines.length && (listRe.test(lines[i]!) || (/^\s{2,}\S/.test(lines[i]!) && items.length))) {
        const l = lines[i]!;
        if (listRe.test(l)) items.push(l.replace(listRe, ""));
        else items[items.length - 1] += " " + l.trim();   // wrapped continuation line
        i++;
      }
      const Tag = listRe === BULLET ? "ul" : "ol";
      out.push(<Tag key={out.length}>{items.map((it, j) => <li key={j}>{inline(it, cites, renderCite)}</li>)}</Tag>);
      continue;
    }

    // Headings are drawn as styled paragraphs.
    const heading = line.match(/^#{1,6}\s+(.*)/);
    if (heading) {
      flush();
      out.push(<p className="md-h" key={out.length}>{inline(heading[1]!, cites, renderCite)}</p>);
      i++;
      continue;
    }
    para.push(line.trim());
    i++;
  }
  flush();
  return out;
}
