// Incremental parser for text/event-stream bodies read with fetch().
// EventSource can't POST, so the chat stream is read and parsed by hand.

/**
 * One SSE message. SSE (server-sent events) is a plain-text HTTP stream: the server
 * keeps the response open and writes `event:` and `data:` lines, and a blank line
 * ends each message. `event` is "message" when the server did not name one;
 * multiple `data:` lines are joined with "\n".
 */
export interface SSEMessage {
  event: string;
  data: string;
}

/**
 * Make a parser for an SSE stream that has already been decoded to text.
 * Call the returned function with each chunk; it calls `onMessage` once per complete message.
 * A chunk may end mid-message, so unfinished text stays in `buffer` for the next chunk.
 */
export function createSSEParser(onMessage: (msg: SSEMessage) => void) {
  let buffer = "";
  return (chunk: string) => {
    buffer += chunk.replace(/\r\n/g, "\n");
    let end: number;
    // Handle every complete message (ended by a blank line); anything after the last one stays buffered.
    while ((end = buffer.indexOf("\n\n")) !== -1) {
      const frame = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      let event = "message";
      const data: string[] = [];
      for (const line of frame.split("\n")) {
        if (line.startsWith(":")) continue; // comment / keep-alive
        const colon = line.indexOf(":");
        const field = colon === -1 ? line : line.slice(0, colon);
        const value = colon === -1 ? "" : line.slice(colon + 1).replace(/^ /, "");
        if (field === "event") event = value;
        else if (field === "data") data.push(value);
      }
      if (data.length) onMessage({ event, data: data.join("\n") });
    }
  };
}
