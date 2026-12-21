import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Box, Text, render, useApp, useInput, useStdout } from 'ink';
import { theme, glyphs, decisionColor } from './theme.js';
import { SSEParser } from './sse.js';
import {
  STREAM_PHASE,
  applyStreamEvent,
  createStreamState,
  failStream,
  restoredInput,
} from './stream_state.js';

const h = React.createElement;

const BACKEND_URL = process.env.REFUND_BACKEND_URL;
const BACKEND_TOKEN = process.env.REFUND_BACKEND_TOKEN || '';
const MODEL_NAME = process.env.REFUND_MODEL || 'gemini-3.8-flash';
const FALLBACK_MODEL = process.env.REFUND_FALLBACK_MODEL || '';
const SOP_SOURCE = process.env.REFUND_SOP_SOURCE || 'Cafe refund SOP.pdf';
const LOG_NAME = process.env.REFUND_LOG_FILE || 'refunds.json';

const HELP_TEXT = [
  'Describe a refund in plain language: purchase date, whether the bill was shown,',
  'whether the item was opened/consumed, amount in INR, and payment method (cash/UPI).',
  'The request date defaults to today unless you mention another date.',
  '',
  'Commands:',
  '  /clear   reset the conversation (refunds.json is kept)',
  '  /help    show this help',
  '  /quit    exit the chatbot',
  'Keys: ↑/↓ recall sent messages · PgUp/PgDn scroll transcript · Esc clear input',
].join('\n');

// ---------- text measuring / wrapping / styled spans ----------

function charWidth(ch) {
  const cp = ch.codePointAt(0);
  if (cp === 0) return 0;
  if (cp < 32 || (cp >= 0x7f && cp < 0xa0)) return 0;
  if (
    (cp >= 0x0300 && cp <= 0x036f) ||
    (cp >= 0x1ab0 && cp <= 0x1aff) ||
    (cp >= 0x20d0 && cp <= 0x20ff) ||
    (cp >= 0xfe20 && cp <= 0xfe2f) ||
    (cp >= 0xfe00 && cp <= 0xfe0f)
  ) {
    return 0;
  }
  if (
    (cp >= 0x1100 && cp <= 0x115f) ||
    (cp >= 0x2e80 && cp <= 0xa4cf) ||
    (cp >= 0xac00 && cp <= 0xd7a3) ||
    (cp >= 0xf900 && cp <= 0xfaff) ||
    (cp >= 0xfe10 && cp <= 0xfe19) ||
    (cp >= 0xfe30 && cp <= 0xfe6f) ||
    (cp >= 0xff00 && cp <= 0xff60) ||
    (cp >= 0xffe0 && cp <= 0xffe6) ||
    (cp >= 0x1f300 && cp <= 0x1faff) ||
    (cp >= 0x20000 && cp <= 0x3fffd)
  ) {
    return 2;
  }
  return 1;
}

function strWidth(str) {
  let width = 0;
  for (const ch of String(str)) width += charWidth(ch);
  return width;
}

const span = (text, style = {}) => ({ text: String(text), ...style });

function spansWidth(spans) {
  return spans.reduce((total, item) => total + strWidth(item.text), 0);
}

function clipSpans(spans, maxWidth) {
  const limit = Math.max(0, maxWidth);
  const out = [];
  let used = 0;
  for (const item of spans) {
    const text = String(item.text ?? '');
    if (!text) continue;
    if (used >= limit) break;
    let piece = '';
    let pieceWidth = 0;
    for (const ch of text) {
      const cw = charWidth(ch);
      if (used + pieceWidth + cw > limit) break;
      piece += ch;
      pieceWidth += cw;
    }
    if (piece) out.push({ ...item, text: piece });
    used += pieceWidth;
    if (used >= limit) break;
  }
  return out;
}

function padSpans(spans, width) {
  const clipped = clipSpans(spans, width);
  const remaining = Math.max(0, width - spansWidth(clipped));
  if (remaining > 0) clipped.push(span(' '.repeat(remaining)));
  return clipped;
}

function splitLongWord(word, width) {
  const chunks = [];
  let chunk = '';
  let chunkWidth = 0;
  for (const ch of word) {
    const cw = charWidth(ch);
    if (chunkWidth > 0 && chunkWidth + cw > width) {
      chunks.push(chunk);
      chunk = '';
      chunkWidth = 0;
    }
    chunk += ch;
    chunkWidth += cw;
  }
  if (chunk) chunks.push(chunk);
  return chunks.length ? chunks : [''];
}

function wrapPlain(text, maxWidth) {
  const width = Math.max(4, maxWidth);
  const paragraphs = String(text ?? '').replace(/\r/g, '').split('\n');
  const lines = [];
  for (const para of paragraphs) {
    if (para.trim() === '') {
      lines.push('');
      continue;
    }
    const words = para.split(/\s+/).filter(Boolean);
    let current = '';
    let currentWidth = 0;
    const flush = () => {
      if (current !== '') {
        lines.push(current);
        current = '';
        currentWidth = 0;
      }
    };
    for (const word of words) {
      const wordWidth = strWidth(word);
      if (wordWidth > width) {
        flush();
        const pieces = splitLongWord(word, width);
        for (let i = 0; i < pieces.length - 1; i += 1) lines.push(pieces[i]);
        current = pieces[pieces.length - 1];
        currentWidth = strWidth(current);
      } else if (currentWidth === 0) {
        current = word;
        currentWidth = wordWidth;
      } else if (currentWidth + 1 + wordWidth <= width) {
        current += ` ${word}`;
        currentWidth += 1 + wordWidth;
      } else {
        flush();
        current = word;
        currentWidth = wordWidth;
      }
    }
    flush();
  }
  return lines.length ? lines : [''];
}

// ---------- box drawing helpers ----------

function topBorder(labelSpans, boxWidth, borderColor) {
  const bw = Math.max(20, boxWidth);
  const label = clipSpans(labelSpans, Math.max(0, bw - 7));
  const fill = Math.max(0, bw - 5 - spansWidth(label));
  return [
    span('┌─ ', { color: borderColor }),
    ...label,
    span(` ${'─'.repeat(fill)}┐`, { color: borderColor }),
  ];
}

function midBorder(label, boxWidth, color) {
  const bw = Math.max(20, boxWidth);
  const labelSpan = clipSpans([span(label, { color })], Math.max(0, bw - 7));
  const fill = Math.max(0, bw - 5 - spansWidth(labelSpan));
  return [
    span('├─ ', { color }),
    ...labelSpan,
    span(` ${'─'.repeat(fill)}┤`, { color }),
  ];
}

function bottomBorder(boxWidth, color) {
  const bw = Math.max(20, boxWidth);
  return [span(`└${'─'.repeat(Math.max(0, bw - 2))}┘`, { color })];
}

function boxLine(contentSpans, boxWidth, borderColor) {
  const bw = Math.max(20, boxWidth);
  const inner = bw - 4;
  return [
    span('│', { color: borderColor }),
    span(' '),
    ...padSpans(contentSpans, inner),
    span(' '),
    span('│', { color: borderColor }),
  ];
}

function indentLine(spans, indent) {
  return indent > 0 ? [span(' '.repeat(indent)), ...spans] : spans;
}

// ---------- header ----------

function buildHeaderLines(width, compact) {
  const title = [
    span(`${glyphs.assistant} `, { color: theme.red, bold: true }),
    span('YoRHa', { color: theme.bright, bold: true }),
    span(' // CHAI CORNER CAFÉ REFUND TERMINAL', { color: theme.beige, bold: true }),
  ];
  const meta = [
    span('SOP ', { color: theme.dim }),
    span(SOP_SOURCE, { color: theme.accent }),
    span('  ·  MODEL ', { color: theme.dim }),
    span(
      FALLBACK_MODEL ? `${MODEL_NAME} → ${FALLBACK_MODEL}` : MODEL_NAME,
      { color: theme.accent },
    ),
    span('  ·  LOG ', { color: theme.dim }),
    span(LOG_NAME, { color: theme.accent }),
  ];
  if (compact) {
    return [
      topBorder(title, width, theme.border),
      boxLine(meta, width, theme.border),
      bottomBorder(width, theme.border),
    ];
  }
  return [
    topBorder(title, width, theme.border),
    boxLine(
      [
        span('UNIT  ', { color: theme.dim }),
        span('Customer Refund Compliance // Chai Corner Café', { color: theme.text }),
      ],
      width,
      theme.border,
    ),
    boxLine(meta, width, theme.border),
    bottomBorder(width, theme.border),
  ];
}

// ---------- verdict card ----------

function addCardRow(lines, indent, bw, borderColor, label, text, labelColor, textColor) {
  const inner = bw - 4;
  const prefix = label ? `${label}  ` : '';
  const prefixWidth = strWidth(prefix);
  const wrapped = wrapPlain(text, Math.max(8, inner - prefixWidth));
  wrapped.forEach((part, index) => {
    let spans;
    if (index === 0) {
      spans = [
        ...(label ? [span(prefix, { color: labelColor, bold: true })] : []),
        span(part, { color: textColor }),
      ];
    } else {
      spans = [span(`${' '.repeat(prefixWidth)}${part}`, { color: textColor })];
    }
    lines.push(indentLine(boxLine(spans, bw, borderColor), indent));
  });
}

function buildEvaluationLines(ev, usableWidth, indent = 2) {
  const bw = Math.max(20, Math.min(usableWidth - indent, 88));
  const bc = decisionColor(ev.decision);
  const inner = bw - 4;
  const lines = [];

  lines.push(
    indentLine(
      topBorder([span('REFUND VERDICT', { color: bc, bold: true })], bw, bc),
      indent,
    ),
  );

  const title = [
    span(`${glyphs.verdict} `, { color: bc, bold: true }),
    span(String(ev.decision || '').toUpperCase(), { color: bc, bold: true }),
  ];
  const idText = ev.id ? `// ${ev.id}` : '';
  const gap = Math.max(1, inner - spansWidth(title) - strWidth(idText));
  lines.push(
    indentLine(
      boxLine([...title, span(' '.repeat(gap)), span(idText, { color: theme.dim })], bw, bc),
      indent,
    ),
  );

  const summary = [
    `₹${ev.amount}`,
    String(ev.payment_method || '').toUpperCase(),
    ev.bill_shown ? 'bill shown' : 'no bill',
    ev.opened ? 'opened' : 'unopened',
    `${ev.purchase_date} → ${ev.request_date} (${ev.days_since_purchase}d)`,
  ].join(' · ');
  addCardRow(lines, indent, bw, bc, 'REQ', summary, theme.dim, theme.text);

  lines.push(indentLine(midBorder('SOP CHECKS', bw, theme.dim), indent));
  for (const check of ev.checks || []) {
    const passed = Boolean(check.passed);
    const isManager =
      ev.decision === 'Ask manager' && /manager/i.test(String(check.message || ''));
    const tagColor = passed ? theme.olive : isManager ? theme.amber : theme.red;
    const textColor = passed ? theme.text : tagColor;
    addCardRow(
      lines,
      indent,
      bw,
      bc,
      passed ? '[PASS]' : '[FAIL]',
      check.message || '',
      tagColor,
      textColor,
    );
  }

  addCardRow(lines, indent, bw, bc, 'ACTION', ev.action || '', bc, theme.text);
  addCardRow(
    lines,
    indent,
    bw,
    bc,
    'LOGGED',
    `${ev.id} → ${LOG_NAME}${ev.saved === false ? ' (not saved)' : ''}`,
    theme.dim,
    theme.dim,
  );
  lines.push(indentLine(bottomBorder(bw, bc), indent));
  return lines;
}

// ---------- transcript ----------

function buildMessageLines(msg, usableWidth) {
  const lines = [];
  const isUser = msg.role === 'user';
  const isSystem = msg.role === 'system';
  const meta = isUser
    ? { label: 'STAFF', glyph: glyphs.user, color: theme.bright }
    : isSystem
      ? { label: 'SYSTEM', glyph: glyphs.system, color: msg.error ? theme.red : theme.amber }
      : { label: 'YoRHa', glyph: glyphs.assistant, color: theme.beige };

  const head = [
    span(`${meta.glyph} `, { color: meta.color, bold: true }),
    span(meta.label, { color: meta.color, bold: true }),
  ];
  if (msg.time) head.push(span(`  // ${msg.time}`, { color: theme.dim }));
  lines.push(head);

  const bodyColor = isSystem
    ? msg.error
      ? theme.red
      : theme.amber
    : isUser
      ? theme.bright
      : theme.text;
  const wrapped = wrapPlain(msg.text ?? '', Math.max(10, usableWidth - 2));
  for (const part of wrapped) {
    lines.push([span('  '), span(part, { color: bodyColor })]);
  }

  if (msg.evaluation) {
    lines.push([]);
    lines.push(...buildEvaluationLines(msg.evaluation, usableWidth, 2));
  }
  lines.push([]);
  return lines;
}

function formatDraft(draft) {
  if (!draft || typeof draft !== 'object') return '';
  const parts = [];
  if (draft.purchase_date) parts.push(`purchase ${draft.purchase_date}`);
  if (draft.bill_shown !== null && draft.bill_shown !== undefined) {
    parts.push(`bill ${draft.bill_shown ? 'yes' : 'no'}`);
  }
  if (draft.opened !== null && draft.opened !== undefined) {
    parts.push(draft.opened ? 'opened' : 'unopened');
  }
  if (draft.amount !== null && draft.amount !== undefined) parts.push(`₹${draft.amount}`);
  if (draft.payment_method) parts.push(String(draft.payment_method).toUpperCase());
  return parts.join(' · ');
}

function buildStatusLine(
  usableWidth,
  { loading, spinnerFrame, scrollOffset, draft, streamStatus },
) {
  const phase = streamStatus?.phase || STREAM_PHASE.IDLE;
  const model = streamStatus?.model || MODEL_NAME;
  let spans;
  if (loading) {
    const spinner = span(`${glyphs.spinner[spinnerFrame % glyphs.spinner.length]} `, {
      color: theme.red,
      bold: true,
    });
    if (phase === STREAM_PHASE.RETRYING) {
      const attempt = streamStatus.attempt || 1;
      const maxAttempts = streamStatus.maxAttempts || attempt;
      const wait =
        streamStatus.delay > 0 ? ` // WAIT ${streamStatus.delay.toFixed(1)}s` : '';
      spans = [
        spinner,
        span('RETRYING', { color: theme.amber, bold: true }),
        span(` // LINK: ${model} // ATTEMPT ${attempt}/${maxAttempts}${wait}`, {
          color: theme.dim,
        }),
      ];
    } else if (phase === STREAM_PHASE.SWITCHING) {
      const fromModel = streamStatus.previousModel || MODEL_NAME;
      spans = [
        spinner,
        span('SWITCHING MODEL', { color: theme.amber, bold: true }),
        span(` // ${fromModel} → ${model}`, { color: theme.dim }),
      ];
    } else {
      spans = [
        spinner,
        span('GENERATING', { color: theme.beige, bold: true }),
        span(` // LINK: ${model} // SOP CHECK PENDING`, { color: theme.dim }),
      ];
    }
  } else if (scrollOffset > 0) {
    spans = [
      span('▲ ', { color: theme.amber }),
      span(`SCROLLBACK +${scrollOffset} lines`, { color: theme.amber }),
      span('  // PgDn to return to live view', { color: theme.dim }),
    ];
  } else if (phase === STREAM_PHASE.COMPLETE) {
    const summary = formatDraft(draft);
    spans = [
      span(`${glyphs.verdict} `, { color: theme.olive, bold: true }),
      span('COMPLETE', { color: theme.olive, bold: true }),
      span(` // LINK: ${model}`, { color: theme.dim }),
      ...(summary ? [span(` · ${summary}`, { color: theme.text })] : []),
    ];
  } else if (phase === STREAM_PHASE.FAILED) {
    spans = [
      span(`${glyphs.system} `, { color: theme.red, bold: true }),
      span('FAILED', { color: theme.red, bold: true }),
      span(' // INPUT RESTORED — EDIT AND RESEND', { color: theme.dim }),
    ];
  } else {
    const summary = formatDraft(draft);
    if (summary) {
      spans = [
        span('◇ ', { color: theme.accent }),
        span('DRAFT ', { color: theme.dim }),
        span(summary, { color: theme.text }),
      ];
    } else {
      spans = [
        span('◇ ', { color: theme.accent }),
        span('READY ', { color: theme.dim }),
        span('Describe the refund · ask about the SOP · /help for commands', {
          color: theme.text,
        }),
      ];
    }
  }
  return padSpans(spans, usableWidth);
}

function buildFooterSpans() {
  return [
    span('ENTER', { color: theme.beige }),
    span(' send  ·  ', { color: theme.dim }),
    span('↑↓', { color: theme.beige }),
    span(' history  ·  ', { color: theme.dim }),
    span('PgUp/PgDn', { color: theme.beige }),
    span(' scroll  ·  ', { color: theme.dim }),
    span('/clear', { color: theme.beige }),
    span(' reset  ·  ', { color: theme.dim }),
    span('/quit', { color: theme.beige }),
    span(' exit', { color: theme.dim }),
  ];
}

// ---------- input box ----------

function buildInputLines(usableWidth, input, cursor, loading) {
  const bw = usableWidth;
  const inner = bw - 4;
  const borderColor = loading ? theme.dim : theme.border;
  const label = loading ? 'INPUT // PROCESSING — ENTER DISABLED' : 'INPUT // ENTER TO SEND';
  const lines = [];
  lines.push(topBorder([span(label, { color: theme.dim })], bw, borderColor));

  const prompt = [
    span(`${glyphs.prompt} `, {
      color: loading ? theme.dim : theme.red,
      bold: true,
    }),
  ];
  const avail = Math.max(4, inner - 2);
  const chars = Array.from(input);
  let contentSpans;
  if (chars.length === 0) {
    contentSpans = [
      ...prompt,
      span(' ', { color: theme.bright, inverse: true }),
      span('  Describe the refund you need to process...', { color: theme.dim }),
    ];
  } else {
    const visibleCount = Math.max(1, avail - 1);
    let start = 0;
    if (cursor > visibleCount - 1) start = cursor - (visibleCount - 1);
    const slice = chars.slice(start, start + visibleCount);
    const rel = Math.max(0, Math.min(cursor - start, slice.length));
    const before = slice.slice(0, rel).join('');
    const at = rel < slice.length ? slice[rel] : ' ';
    const after = rel < slice.length ? slice.slice(rel + 1).join('') : '';
    const textColor = loading ? theme.dim : theme.bright;
    contentSpans = [
      ...prompt,
      span(before, { color: textColor }),
      span(at, { color: textColor, inverse: true, bold: true }),
      span(after, { color: textColor }),
    ];
  }
  lines.push(boxLine(contentSpans, bw, borderColor));
  lines.push(bottomBorder(bw, borderColor));
  return lines;
}

// ---------- terminal size ----------

function useTerminalSize() {
  const { stdout } = useStdout();
  const [size, setSize] = useState(() => ({
    columns: stdout?.columns || process.stdout.columns || 100,
    rows: stdout?.rows || process.stdout.rows || 30,
  }));
  useEffect(() => {
    if (!stdout || typeof stdout.on !== 'function') return undefined;
    const onResize = () => {
      setSize({
        columns: stdout.columns || process.stdout.columns || 100,
        rows: stdout.rows || process.stdout.rows || 30,
      });
    };
    stdout.on('resize', onResize);
    return () => {
      stdout.off('resize', onResize);
    };
  }, [stdout]);
  return size;
}

// ---------- rows ----------

function LineRow({ spans, width }) {
  const safe = padSpans(Array.isArray(spans) ? spans : [], width);
  const nodes = safe
    .filter((item) => item.text.length > 0)
    .map((item, index) =>
      h(
        Text,
        {
          key: index,
          color: item.color || theme.text,
          backgroundColor: theme.bg,
          bold: Boolean(item.bold),
          inverse: Boolean(item.inverse),
          underline: Boolean(item.underline),
        },
        item.text,
      ),
    );
  return h(
    Text,
    {
      wrap: 'truncate-end',
      color: theme.text,
      backgroundColor: theme.bg,
    },
    nodes.length ? nodes : ' ',
  );
}

// ---------- messages ----------

let nextMessageId = 1;
function makeMessageId() {
  nextMessageId += 1;
  return `m${nextMessageId}`;
}

function clockLabel() {
  const now = new Date();
  return `${String(now.getHours()).padStart(2, '0')}:${String(now.getMinutes()).padStart(2, '0')}`;
}

function makeGreeting() {
  return {
    id: makeMessageId(),
    role: 'assistant',
    text: 'Tell me about the refund you need to process.',
    time: clockLabel(),
  };
}

function App() {
  const { exit } = useApp();
  const size = useTerminalSize();
  const usableWidth = Math.max(24, (size.columns || 100) - 1);
  const layoutRows = Math.max(10, (size.rows || 30) - 1);
  const compact = layoutRows < 18;

  const headerLines = useMemo(
    () => buildHeaderLines(usableWidth, compact),
    [usableWidth, compact],
  );
  const chromeRows = headerLines.length + 1 + 3 + (compact ? 0 : 1);
  const viewportRows = Math.max(3, layoutRows - chromeRows);

  const [messages, setMessages] = useState(() => [makeGreeting()]);
  const [input, setInput] = useState('');
  const [cursor, setCursor] = useState(0);
  const [loading, setLoading] = useState(false);
  const [draft, setDraft] = useState(null);
  const [scrollOffset, setScrollOffset] = useState(0);
  const [sentHistory, setSentHistory] = useState([]);
  const [historyIndex, setHistoryIndex] = useState(-1);
  const [spinnerFrame, setSpinnerFrame] = useState(0);
  const [streamStatus, setStreamStatus] = useState(() =>
    createStreamState({ model: MODEL_NAME, fallbackModel: FALLBACK_MODEL }),
  );

  useEffect(() => {
    if (!loading) return undefined;
    const timer = setInterval(() => {
      setSpinnerFrame((frame) => (frame + 1) % glyphs.spinner.length);
    }, 110);
    return () => clearInterval(timer);
  }, [loading]);

  const submit = useCallback(
    async (rawInput) => {
      const text = String(rawInput ?? '').trim();
      if (!text || loading) return;

      if (text === '/quit' || text === '/exit') {
        exit();
        return;
      }
      if (text === '/clear' || text === '/reset') {
        setInput('');
        setCursor(0);
        setHistoryIndex(-1);
        setScrollOffset(0);
        setDraft(null);
        setStreamStatus(
          createStreamState({ model: MODEL_NAME, fallbackModel: FALLBACK_MODEL }),
        );
        try {
          await fetch(`${BACKEND_URL}/reset`, {
            method: 'POST',
            headers: { 'X-Refund-Token': BACKEND_TOKEN },
          });
        } catch {
          // Backend unavailable: still reset the local transcript.
        }
        setMessages([makeGreeting()]);
        return;
      }
      if (text === '/help') {
        setMessages((prev) => [
          ...prev,
          { id: makeMessageId(), role: 'system', text: HELP_TEXT, time: clockLabel() },
        ]);
        setInput('');
        setCursor(0);
        setScrollOffset(0);
        return;
      }

      setMessages((prev) => [
        ...prev,
        { id: makeMessageId(), role: 'user', text, time: clockLabel() },
      ]);
      setSentHistory((prev) => [text, ...prev].slice(0, 100));
      setHistoryIndex(-1);
      setInput('');
      setCursor(0);
      setLoading(true);
      setScrollOffset(0);

      let streamState = createStreamState({
        model: MODEL_NAME,
        fallbackModel: FALLBACK_MODEL,
        userMessage: text,
      });
      setStreamStatus(streamState);

      const assistantId = makeMessageId();
      const assistantTime = clockLabel();
      let placeholderAdded = false;
      let receivedFinal = false;
      let reader = null;

      const ensurePlaceholder = () => {
        if (placeholderAdded) return;
        placeholderAdded = true;
        setMessages((prev) => [
          ...prev,
          {
            id: assistantId,
            role: 'assistant',
            text: '',
            time: assistantTime,
          },
        ]);
      };

      const updateAssistant = (patch) => {
        setMessages((prev) =>
          prev.map((msg) => (msg.id === assistantId ? { ...msg, ...patch } : msg)),
        );
      };

      const removePlaceholder = () => {
        if (!placeholderAdded) return;
        setMessages((prev) => prev.filter((msg) => msg.id !== assistantId));
      };

      const handleEvent = (evt) => {
        if (!evt || typeof evt.event !== 'string') return false;
        if (evt.event === 'status') {
          streamState = applyStreamEvent(streamState, evt);
          setStreamStatus(streamState);
          return false;
        }
        if (evt.event === 'reset') {
          streamState = applyStreamEvent(streamState, evt);
          setStreamStatus(streamState);
          if (placeholderAdded) {
            updateAssistant({
              text: streamState.text,
              evaluation: null,
            });
          }
          return false;
        }
        if (evt.event === 'delta') {
          streamState = applyStreamEvent(streamState, evt);
          setStreamStatus(streamState);
          if (streamState.text) {
            ensurePlaceholder();
            updateAssistant({
              text: streamState.text,
            });
          }
          return false;
        }
        if (evt.event === 'final') {
          streamState = applyStreamEvent(streamState, evt);
          setStreamStatus(streamState);
          const payload = streamState.finalPayload;
          ensurePlaceholder();
          if (payload.draft !== undefined) setDraft(payload.draft);
          updateAssistant({
            text: streamState.text,
            evaluation: payload.evaluation || null,
          });
          receivedFinal = true;
          return true;
        }
        if (evt.event === 'error') {
          streamState = applyStreamEvent(streamState, evt);
          setStreamStatus(streamState);
          throw new Error(streamState.failure);
        }
        return false;
      };

      try {
        const response = await fetch(`${BACKEND_URL}/chat/stream`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-Refund-Token': BACKEND_TOKEN,
          },
          body: JSON.stringify({ message: text }),
        });
        if (!response.ok) {
          let data = {};
          try {
            data = await response.json();
          } catch {
            data = {};
          }
          throw new Error(data.error || `Request failed (${response.status})`);
        }
        if (!response.body) {
          throw new Error('Streaming response body is unavailable.');
        }
        reader = response.body.getReader();
        const decoder = new TextDecoder('utf-8');
        const parser = new SSEParser();
        let stopReading = false;
        while (!stopReading) {
          const { value, done } = await reader.read();
          if (done) break;
          const chunk = decoder.decode(value, { stream: true });
          for (const evt of parser.feed(chunk)) {
            if (handleEvent(evt)) {
              stopReading = true;
              break;
            }
          }
        }
        if (!receivedFinal) {
          const tail = decoder.decode();
          if (tail) {
            for (const evt of parser.feed(tail)) {
              if (handleEvent(evt)) break;
            }
          }
          if (!receivedFinal) {
            for (const evt of parser.finish()) {
              if (handleEvent(evt)) break;
            }
          }
        }
        if (!receivedFinal) {
          throw new Error('The response stream ended before completion.');
        }
      } catch (err) {
        const message = err && err.message ? err.message : String(err);
        streamState = failStream(streamState, message);
        setStreamStatus(streamState);
        removePlaceholder();
        const restored = restoredInput(streamState);
        setInput(restored);
        setCursor(Array.from(restored).length);
        setHistoryIndex(-1);
        setMessages((prev) => [
          ...prev,
          {
            id: makeMessageId(),
            role: 'system',
            text:
              `Request failed: ${message}\n` +
              'Incomplete output was cleared; your message was restored to the input box.',
            time: clockLabel(),
            error: true,
          },
        ]);
      } finally {
        if (reader) {
          try {
            await reader.cancel();
          } catch {
            // Stream already closed.
          }
        }
        setLoading(false);
        setScrollOffset(0);
      }
    },
    [loading, exit],
  );

  const allLines = useMemo(() => {
    const out = [[]];
    for (const message of messages) {
      out.push(...buildMessageLines(message, usableWidth));
    }
    return out;
  }, [messages, usableWidth]);

  const maxScroll = Math.max(0, allLines.length - viewportRows);
  const clampedOffset = Math.min(Math.max(0, scrollOffset), maxScroll);
  const end = allLines.length - clampedOffset;
  const start = Math.max(0, end - viewportRows);
  const visible = allLines.slice(start, start + viewportRows);
  while (visible.length < viewportRows) visible.push([]);

  useInput((char, key) => {
    if (key.ctrl && char === 'c') {
      exit();
      return;
    }
    if (key.pageUp) {
      setScrollOffset((offset) =>
        Math.min(
          maxScroll,
          Math.max(0, Math.min(offset, maxScroll)) + Math.max(1, viewportRows - 2),
        ),
      );
      return;
    }
    if (key.pageDown) {
      setScrollOffset((offset) =>
        Math.max(
          0,
          Math.min(offset, maxScroll) - Math.max(1, viewportRows - 2),
        ),
      );
      return;
    }
    if (key.return) {
      const trimmed = input.trim();
      if (trimmed === '/quit' || trimmed === '/exit') {
        exit();
        return;
      }
      if (!loading) submit(input);
      return;
    }

    const chars = Array.from(input);
    const cpos = Math.max(0, Math.min(cursor, chars.length));
    const replaceLine = (nextChars, nextCursor) => {
      setInput(nextChars.join(''));
      setCursor(Math.max(0, Math.min(nextCursor, nextChars.length)));
    };
    const insert = (text) => {
      const inserted = Array.from(text);
      replaceLine(
        [...chars.slice(0, cpos), ...inserted, ...chars.slice(cpos)],
        cpos + inserted.length,
      );
    };

    if (key.escape) {
      setInput('');
      setCursor(0);
      return;
    }
    if (key.leftArrow) {
      setCursor(Math.max(0, cpos - 1));
      return;
    }
    if (key.rightArrow) {
      setCursor(Math.min(chars.length, cpos + 1));
      return;
    }
    if (key.home || (key.ctrl && char === 'a')) {
      setCursor(0);
      return;
    }
    if (key.end || (key.ctrl && char === 'e')) {
      setCursor(chars.length);
      return;
    }
    if (key.upArrow) {
      if (sentHistory.length === 0) return;
      const nextIndex =
        historyIndex < 0 ? 0 : Math.min(sentHistory.length - 1, historyIndex + 1);
      setHistoryIndex(nextIndex);
      const value = sentHistory[nextIndex] || '';
      setInput(value);
      setCursor(Array.from(value).length);
      return;
    }
    if (key.downArrow) {
      if (historyIndex < 0) return;
      const nextIndex = historyIndex - 1;
      setHistoryIndex(nextIndex);
      if (nextIndex < 0) {
        setInput('');
        setCursor(0);
      } else {
        const value = sentHistory[nextIndex] || '';
        setInput(value);
        setCursor(Array.from(value).length);
      }
      return;
    }
    // Ink reports most terminals' Backspace key (DEL / \x7f) as `key.delete`.
    // Treat both Backspace and Delete as backspace so editing always works.
    if (key.backspace || key.delete) {
      if (cpos > 0) {
        replaceLine([...chars.slice(0, cpos - 1), ...chars.slice(cpos)], cpos - 1);
      }
      return;
    }
    if (key.ctrl && char === 'u') {
      replaceLine(chars.slice(cpos), 0);
      return;
    }
    if (key.ctrl && char === 'k') {
      replaceLine(chars.slice(0, cpos), cpos);
      return;
    }
    if (key.ctrl || key.meta || key.tab) return;
    if (char) {
      const clean = char.replace(/\r\n?/g, ' ').replace(/[\x00-\x1f\x7f]/g, '');
      if (clean) insert(clean);
    }
  });

  const statusSpans = buildStatusLine(usableWidth, {
    loading,
    spinnerFrame,
    scrollOffset: clampedOffset,
    draft,
    streamStatus,
  });
  const inputLines = buildInputLines(usableWidth, input, cursor, loading);
  const children = [];
  headerLines.forEach((line, index) => {
    children.push(h(LineRow, { key: `h-${index}`, spans: line, width: usableWidth }));
  });
  visible.forEach((line, index) => {
    children.push(h(LineRow, { key: `v-${index}`, spans: line, width: usableWidth }));
  });
  children.push(h(LineRow, { key: 'status', spans: statusSpans, width: usableWidth }));
  inputLines.forEach((line, index) => {
    children.push(h(LineRow, { key: `i-${index}`, spans: line, width: usableWidth }));
  });
  if (!compact) {
    children.push(
      h(LineRow, { key: 'footer', spans: buildFooterSpans(), width: usableWidth }),
    );
  }

  return h(Box, { flexDirection: 'column', width: usableWidth }, children);
}

if (!BACKEND_URL) {
  console.error('REFUND_BACKEND_URL is not set. Run the chatbot via: python chatbot_refund.py');
  process.exit(1);
}

render(h(App));
