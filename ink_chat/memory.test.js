import test from 'node:test';
import assert from 'node:assert/strict';
import {
  formatMemoryControlResult,
  formatMemoryShow,
  formatMemoryStatus,
  parseMemoryCommand,
} from './memory.js';

const SAMPLE = {
  enabled: true,
  corrupt: false,
  exists: true,
  path: 'data/yorha_diary.json',
  updated_at: '2026-12-22T02:00:00+05:30',
  char_count: 412,
  max_chars: 3000,
  warning: null,
  diary: {
    operator_summary: 'Prefers concise, direct replies; provisional impression.',
    communication_preferences: ['Prefers concise replies.'],
    recurring_context: ['Often handles café refund-desk tasks.'],
    recent_observations: ['Seems to prefer dry humour.'],
  },
};

test('non-memory messages are not intercepted', () => {
  assert.equal(parseMemoryCommand('hello'), null);
  assert.equal(parseMemoryCommand('/memories'), null);
  assert.equal(parseMemoryCommand('/memoryx on'), null);
  assert.equal(parseMemoryCommand('/help'), null);
  assert.equal(parseMemoryCommand(''), null);
});

test('/memory commands parse locally', () => {
  assert.deepEqual(parseMemoryCommand('/memory'), { type: 'status' });
  assert.deepEqual(parseMemoryCommand('  /MEMORY   '), { type: 'status' });
  assert.deepEqual(parseMemoryCommand('/memory show'), { type: 'show' });
  assert.deepEqual(parseMemoryCommand('/memory on'), {
    type: 'control',
    action: 'on',
  });
  assert.deepEqual(parseMemoryCommand('/memory off'), {
    type: 'control',
    action: 'off',
  });
  assert.deepEqual(parseMemoryCommand('/memory clear'), {
    type: 'control',
    action: 'clear',
  });
  assert.equal(parseMemoryCommand('/memory show extra').type, 'error');
  assert.equal(parseMemoryCommand('/memory on now').type, 'error');
  assert.equal(parseMemoryCommand('/memory delete').type, 'error');
});

test('memory status and show display the diary state and contents', () => {
  const status = formatMemoryStatus(SAMPLE);
  assert.match(status, /Memory: ON/);
  assert.match(status, /data\/yorha_diary\.json/);
  assert.match(status, /local only, not synced/);
  assert.match(status, /Usage: 412\/3000 chars/);
  assert.match(status, /Summary: Prefers concise/);
  assert.match(status, /Preferences: 1 · Context: 1 · Observations: 1/);
  assert.match(status, /Top preference: Prefers concise replies\./);

  const show = formatMemoryShow(SAMPLE);
  assert.match(show, /Provisional operator summary:/);
  assert.match(show, /Prefers concise, direct replies/);
  assert.match(show, /Confirmed\/repeated communication preferences:/);
  assert.match(show, /- Prefers concise replies\./);
  assert.match(show, /Recurring work context:/);
  assert.match(show, /- Often handles café refund-desk tasks\./);
  assert.match(show, /Recent tentative observations:/);
  assert.match(show, /- Seems to prefer dry humour\./);
});

test('memory display handles disabled, empty, and corrupted diaries', () => {
  const disabled = {
    ...SAMPLE,
    enabled: false,
    diary: {
      operator_summary: '',
      communication_preferences: [],
      recurring_context: [],
      recent_observations: [],
    },
  };
  assert.match(formatMemoryStatus(disabled), /Memory: OFF/);
  assert.match(formatMemoryStatus(disabled), /Summary: \(none\)/);
  assert.match(formatMemoryShow(disabled), /\(none\)/);

  const corrupt = {
    ...SAMPLE,
    enabled: false,
    corrupt: true,
    warning: 'Diary file is unreadable.',
  };
  const corruptStatus = formatMemoryStatus(corrupt);
  assert.match(corruptStatus, /CORRUPTED \/ UNAVAILABLE/);
  assert.match(corruptStatus, /Warning: Diary file is unreadable\./);
  assert.match(corruptStatus, /\/memory clear/);
  assert.match(formatMemoryShow(corrupt), /contents above are not loaded/);
});

test('memory control results are concise and keep the stored file', () => {
  assert.equal(
    formatMemoryControlResult('on', SAMPLE),
    'Memory enabled. Diary: data/yorha_diary.json',
  );
  assert.match(
    formatMemoryControlResult('off', SAMPLE),
    /Memory disabled\. Existing diary kept at data\/yorha_diary\.json/,
  );
  assert.match(
    formatMemoryControlResult('clear', { ...SAMPLE, enabled: false }),
    /Memory cleared\. Diary contents erased; memory is OFF\./,
  );
});
