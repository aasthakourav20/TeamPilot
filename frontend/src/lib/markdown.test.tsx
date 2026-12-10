import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { renderMarkdown } from "./markdown";
import type { Citation } from "./types";

const cite: Citation = { n: 1, document_id: 4, title: "Leave Policy", filename: "l.pdf", page: 2, section: null, snippet: "", score: 1 };
const chip = (c: Citation) => <a data-cite={c.n} key={c.n}>{c.n}</a>;

describe("renderMarkdown", () => {
  it("renders lists, bold, code, tables and citation chips", () => {
    const md = "Two requests:\n\n- **Priya**, 3 days [1]\n- Rahul, `CL`\n\n| Name | Days |\n|---|---|\n| Priya | 3 |\n\n1. first\n2. second";
    const { container } = render(<div>{renderMarkdown(md, [cite], chip)}</div>);
    expect(container.querySelectorAll("ul > li")).toHaveLength(2);
    expect(container.querySelector("strong")?.textContent).toBe("Priya");
    expect(container.querySelector("code")?.textContent).toBe("CL");
    expect(container.querySelector("[data-cite='1']")).not.toBeNull();
    expect(container.querySelectorAll("tbody tr")).toHaveLength(1);
    expect(container.querySelectorAll("ol > li")).toHaveLength(2);
  });

  it("leaves unknown citation numbers as text and never renders raw HTML", () => {
    const { container } = render(<div>{renderMarkdown("See [7]. <img src=x onerror=alert(1)>", [cite], chip)}</div>);
    expect(container.textContent).toContain("[7]");
    expect(container.querySelector("img")).toBeNull();
  });
});
