import test from 'node:test';
import assert from 'node:assert/strict';
import {
  DEFAULT_TONE,
  formatToneList,
  formatToneShow,
  parseToneCommand,
  toneChangedMessage,
  toneHeaderLabel,
} from './tone.js';

const BUILTINS = [
  'default',
  'angry',
  'tsundere',
  'sarcastic',
  'professional',
  'chaotic',
  'friendly',
];

test('non-tone messages are not intercepted', () => {
  assert.equal(parseToneCommand('hello'), null);
  assert.equal(parseToneCommand('/help'), null);
  assert.equal(parseToneCommand('/toned'), null);
  assert.equal(parseToneCommand('/tonex angry'), null);
  assert.equal(parseToneCommand(''), null);
});

test('/tone and /tone list request the catalog', () => {
  assert.deepEqual(parseToneCommand('/tone'), { type: 'show' });
  assert.deepEqual(parseToneCommand('  /tone   '), { type: 'show' });
  assert.deepEqual(parseToneCommand('/tone list'), { type: 'list' });
  assert.deepEqual(parseToneCommand('/TONE LIST'), { type: 'list' });
});

test('every built-in tone is parsed as a local selection', () => {
  for (const tone of BUILTINS) {
    assert.deepEqual(parseToneCommand(`/tone ${tone}`), { type: 'set', tone });
  }
});

test('default and reset select the default personality', () => {
  assert.deepEqual(parseToneCommand('/tone default'), {
    type: 'set',
    tone: 'default',
  });
  assert.deepEqual(parseToneCommand('/tone reset'), {
    type: 'set',
    tone: 'default',
  });
});

test('custom tone descriptions keep their natural-language text', () => {
  assert.deepEqual(
    parseToneCommand('/tone custom  dry,   deadpan, but kind  '),
    { type: 'custom', description: 'dry,   deadpan, but kind' },
  );
  assert.deepEqual(parseToneCommand('/tone CUSTOM Excitable pirate'), {
    type: 'custom',
    description: 'Excitable pirate',
  });
});

test('missing or malformed custom commands are rejected locally', () => {
  assert.equal(parseToneCommand('/tone custom').type, 'error');
  assert.equal(parseToneCommand('/tone custom   ').type, 'error');
  assert.equal(parseToneCommand('/tone angry please').type, 'error');
  assert.equal(parseToneCommand('/tone list extra').type, 'error');
});

test('unknown single-word tone names are left for backend validation', () => {
  assert.deepEqual(parseToneCommand('/tone grumpy'), {
    type: 'set',
    tone: 'grumpy',
  });
});

test('tone display helpers show the active tone and catalog', () => {
  const available = [
    { id: 'default', name: 'Default', description: 'Dry and observant.' },
    { id: 'angry', name: 'Angry', description: 'Blunt but helpful.' },
  ];
  const current = {
    id: 'angry',
    name: 'Angry',
    description: 'Blunt but helpful.',
    custom: false,
  };
  const show = formatToneShow(current, available);
  assert.match(show, /Current personality: Angry/);
  assert.match(show, /default — Dry and observant\./);
  assert.match(show, /angry — Blunt but helpful\. \(active\)/);
  assert.match(show, /custom <description>/);

  const list = formatToneList(current, available);
  assert.match(list, /Active: Angry/);
  assert.match(list, /\(active\)/);
  assert.equal(toneChangedMessage(current), 'Personality changed: Angry');
  assert.equal(toneHeaderLabel(current), 'Angry');
  assert.equal(toneHeaderLabel(null), 'Default');
  assert.equal(DEFAULT_TONE.name, 'Default');
});
