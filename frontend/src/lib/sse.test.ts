import { describe, expect, it } from "vitest";
import { createSSEParser, type SSEMessage } from "./sse";

describe("createSSEParser", () => {
  it("parses frames split across chunks, skips comments, joins multi-line data", () => {
    const got: SSEMessage[] = [];
    const push = createSSEParser((m) => got.push(m));
    push("retry: 3000\n\n: ping\n\nevent: step\nda");
    push('ta: {"step": 1}\n\nevent: answer\r\ndata: line one\r\ndata: line two\r\n\r\n');
    push("data: no event name\n\n");
    expect(got).toEqual([
      { event: "step", data: '{"step": 1}' },
      { event: "answer", data: "line one\nline two" },
      { event: "message", data: "no event name" },
    ]);
  });
});
