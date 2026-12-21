import test from 'node:test';
import assert from 'node:assert/strict';
import { SSEParser } from './sse.js';

function parseAll(chunks) {
  const parser = new SSEParser();
  const events = [];
  for (const chunk of chunks) events.push(...parser.feed(chunk));
  events.push(...parser.finish());
  return events;
}

test('parses complete and split SSE events', () => {
  const input =
    'event: delta\ndata: {"text":"Hel"}\n\n' +
    'event: delta\ndata: {"text":"lo"}\n\n' +
    'event: final\ndata: {"reply":"Hello"}\n\n';
  for (let split = 0; split <= input.length; split += 1) {
    const events = parseAll([input.slice(0, split), input.slice(split)]);
    assert.deepEqual(events, [
      { event: 'delta', data: '{"text":"Hel"}' },
      { event: 'delta', data: '{"text":"lo"}' },
      { event: 'final', data: '{"reply":"Hello"}' },
    ]);
  }
});

test('handles one-character chunks and CRLF boundaries', () => {
  const input =
    'event: delta\r\ndata: {"text":"café"}\r\n\r\n' +
    'event: final\r\ndata: {"reply":"ok"}\r\n\r\n';
  const events = parseAll([...input]);
  assert.deepEqual(events, [
    { event: 'delta', data: '{"text":"café"}' },
    { event: 'final', data: '{"reply":"ok"}' },
  ]);
});

test('handles LF, CR, comments, multi-line data, and multiple events', () => {
  const input =
    ': keep-alive\n' +
    'event: delta\ndata: line one\ndata: line two\n\n' +
    'data: plain\n\n' +
    'event: final\rdata: {"reply":"done"}\r\r';
  const events = parseAll([input]);
  assert.deepEqual(events, [
    { event: 'delta', data: 'line one\nline two' },
    { event: 'message', data: 'plain' },
    { event: 'final', data: '{"reply":"done"}' },
  ]);
});

test('decodes UTF-8 split across arbitrary byte chunks', () => {
  const text =
    'event: delta\ndata: {"text":"₹ café 😀"}\n\n' +
    'event: final\ndata: {"reply":"done"}\n\n';
  const bytes = new TextEncoder().encode(text);
  for (let split = 1; split < bytes.length; split += 1) {
    const parser = new SSEParser();
    const decoder = new TextDecoder('utf-8');
    const events = [];
    events.push(...parser.feed(decoder.decode(bytes.slice(0, split), { stream: true })));
    events.push(
      ...parser.feed(
        decoder.decode(bytes.slice(split), { stream: true }) + decoder.decode(),
      ),
    );
    events.push(...parser.finish());
    assert.deepEqual(events, [
      { event: 'delta', data: '{"text":"₹ café 😀"}' },
      { event: 'final', data: '{"reply":"done"}' },
    ]);
  }
});

test('finish flushes a final event without trailing blank line', () => {
  const parser = new SSEParser();
  assert.deepEqual(parser.feed('event: final\ndata: {"reply":"last"}'), []);
  assert.deepEqual(parser.finish(), [
    { event: 'final', data: '{"reply":"last"}' },
  ]);
});
