// Incremental parser for Server-Sent Events text.
// Feed decoded UTF-8 chunks from a streaming fetch body; complete events are
// returned even when lines, events, or multi-byte characters split arbitrarily.

export class SSEParser {
  constructor() {
    this.lineBuffer = '';
    this.skipLf = false;
    this.eventName = '';
    this.dataLines = [];
  }

  feed(chunk) {
    const events = [];
    const text = String(chunk ?? '');
    for (const ch of text) {
      if (this.skipLf) {
        this.skipLf = false;
        if (ch === '\n') continue;
      }
      if (ch === '\r') {
        this.handleLine(this.lineBuffer, events);
        this.lineBuffer = '';
        this.skipLf = true;
      } else if (ch === '\n') {
        this.handleLine(this.lineBuffer, events);
        this.lineBuffer = '';
      } else {
        this.lineBuffer += ch;
      }
    }
    return events;
  }

  finish() {
    const events = [];
    if (this.lineBuffer) {
      this.handleLine(this.lineBuffer, events);
      this.lineBuffer = '';
    }
    this.dispatch(events);
    this.skipLf = false;
    return events;
  }

  handleLine(line, events) {
    if (line === '') {
      this.dispatch(events);
      return;
    }
    if (line.startsWith(':')) return;
    const colon = line.indexOf(':');
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? '' : line.slice(colon + 1);
    if (value.startsWith(' ')) value = value.slice(1);
    if (field === 'event') {
      this.eventName = value;
    } else if (field === 'data') {
      this.dataLines.push(value);
    }
  }

  dispatch(events) {
    if (this.dataLines.length > 0) {
      events.push({
        event: this.eventName || 'message',
        data: this.dataLines.join('\n'),
      });
    }
    this.eventName = '';
    this.dataLines = [];
  }
}
