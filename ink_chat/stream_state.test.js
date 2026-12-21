import test from 'node:test';
import assert from 'node:assert/strict';
import {
  STREAM_PHASE,
  applyStreamEvent,
  createStreamState,
  failStream,
  isBusy,
  restoredInput,
} from './stream_state.js';

const event = (name, payload) => ({
  event: name,
  data: typeof payload === 'string' ? payload : JSON.stringify(payload),
});

test('starts idle and tracks normal generation through completion', () => {
  let state = createStreamState({
    model: 'primary-model',
    fallbackModel: 'fallback-model',
    userMessage: 'Customer bought coffee',
  });
  assert.equal(state.phase, STREAM_PHASE.IDLE);
  assert.equal(isBusy(state), false);
  assert.equal(state.fallbackModel, 'fallback-model');

  state = applyStreamEvent(
    state,
    event('status', {
      state: 'generating',
      model: 'primary-model',
      message: 'Generating with primary-model...',
    }),
  );
  assert.equal(state.phase, STREAM_PHASE.GENERATING);
  assert.equal(state.model, 'primary-model');
  assert.equal(isBusy(state), true);
  assert.equal(state.statusMessage, 'Generating with primary-model...');

  state = applyStreamEvent(state, event('delta', { text: 'Checking ' }));
  state = applyStreamEvent(state, event('delta', { text: 'the SOP.' }));
  assert.equal(state.text, 'Checking the SOP.');
  assert.equal(state.phase, STREAM_PHASE.GENERATING);

  const finalPayload = {
    reply: 'Checking the SOP.',
    action: 'evaluate',
    evaluation: { id: 'RF-1', decision: 'Approve' },
    model: 'primary-model',
  };
  state = applyStreamEvent(state, event('final', finalPayload));
  assert.equal(state.phase, STREAM_PHASE.COMPLETE);
  assert.equal(state.done, true);
  assert.equal(isBusy(state), false);
  assert.equal(state.text, 'Checking the SOP.');
  assert.deepEqual(state.finalPayload, finalPayload);
  assert.equal(state.failure, null);
});

test('tracks retrying and switching status details', () => {
  let state = createStreamState({
    model: 'primary-model',
    fallbackModel: 'fallback-model',
  });
  state = applyStreamEvent(
    state,
    event('status', {
      state: 'retrying',
      model: 'primary-model',
      attempt: 2,
      max_attempts: 3,
      delay: 1.5,
      message: 'Retrying primary-model (attempt 2/3)...',
    }),
  );
  assert.equal(state.phase, STREAM_PHASE.RETRYING);
  assert.equal(state.model, 'primary-model');
  assert.equal(state.attempt, 2);
  assert.equal(state.maxAttempts, 3);
  assert.equal(state.delay, 1.5);
  assert.equal(isBusy(state), true);

  state = applyStreamEvent(
    state,
    event('status', {
      state: 'generating',
      model: 'primary-model',
      message: 'Generating with primary-model...',
    }),
  );
  assert.equal(state.phase, STREAM_PHASE.GENERATING);
  assert.equal(state.attempt, 2);
  assert.equal(state.maxAttempts, 3);

  state = applyStreamEvent(
    state,
    event('status', {
      state: 'switching',
      from_model: 'primary-model',
      model: 'fallback-model',
      message: 'Switching to fallback model fallback-model...',
    }),
  );
  assert.equal(state.phase, STREAM_PHASE.SWITCHING);
  assert.equal(state.previousModel, 'primary-model');
  assert.equal(state.model, 'fallback-model');
  assert.equal(state.attempt, 0);
  assert.equal(state.maxAttempts, 0);
  assert.equal(isBusy(state), true);
});

test('reset clears incomplete text and fallback output never concatenates', () => {
  let state = createStreamState({
    model: 'primary-model',
    fallbackModel: 'fallback-model',
  });
  state = applyStreamEvent(
    state,
    event('status', { state: 'generating', model: 'primary-model' }),
  );
  state = applyStreamEvent(state, event('delta', { text: 'PARTIAL PRIMARY' }));
  assert.equal(state.text, 'PARTIAL PRIMARY');

  state = applyStreamEvent(
    state,
    event('reset', {
      reason: 'MAX_TOKENS',
      message: 'Incomplete response cleared; retrying with a clean generation.',
    }),
  );
  assert.equal(state.text, '');
  assert.equal(state.resetCount, 1);
  assert.equal(state.lastResetReason, 'MAX_TOKENS');

  state = applyStreamEvent(
    state,
    event('status', {
      state: 'switching',
      from_model: 'primary-model',
      model: 'fallback-model',
    }),
  );
  state = applyStreamEvent(state, event('delta', { text: 'Clean ' }));
  state = applyStreamEvent(state, event('delta', { text: 'fallback' }));
  assert.equal(state.text, 'Clean fallback');

  state = applyStreamEvent(
    state,
    event('final', { reply: 'Clean fallback', model: 'fallback-model' }),
  );
  assert.equal(state.text, 'Clean fallback');
  assert.equal(state.finalPayload.reply, 'Clean fallback');
  assert.ok(!state.text.includes('PARTIAL PRIMARY'));
});

test('error clears partial output, records failure, and preserves user input', () => {
  let state = createStreamState({
    model: 'primary-model',
    fallbackModel: 'fallback-model',
    userMessage: 'Customer bought coffee',
  });
  state = applyStreamEvent(state, event('delta', { text: 'Partial answer' }));
  assert.equal(state.text, 'Partial answer');

  state = applyStreamEvent(
    state,
    event('error', {
      error: 'All configured Gemini models failed. Last error: 503',
    }),
  );
  assert.equal(state.phase, STREAM_PHASE.FAILED);
  assert.equal(state.text, '');
  assert.equal(state.done, true);
  assert.equal(isBusy(state), false);
  assert.equal(state.failure, 'All configured Gemini models failed. Last error: 503');
  assert.equal(state.finalPayload, null);
  assert.equal(restoredInput(state), 'Customer bought coffee');
});

test('failStream handles transport failures without an SSE error event', () => {
  let state = createStreamState({
    model: 'primary-model',
    userMessage: 'Original message',
  });
  state = applyStreamEvent(state, event('delta', { text: 'Half a reply' }));
  state = failStream(state, 'The response stream ended before completion.');
  assert.equal(state.phase, STREAM_PHASE.FAILED);
  assert.equal(state.text, '');
  assert.equal(state.failure, 'The response stream ended before completion.');
  assert.equal(restoredInput(state), 'Original message');
  assert.equal(isBusy(state), false);

  const fallback = failStream(state, '   ');
  assert.equal(fallback.failure, 'Streaming request failed.');
});

test('final without a reply uses a clear fallback reply', () => {
  let state = createStreamState({ model: 'primary-model' });
  state = applyStreamEvent(state, event('final', { reply: '', model: 'fallback-model' }));
  assert.equal(state.phase, STREAM_PHASE.COMPLETE);
  assert.equal(state.text, 'I could not generate a reply. Please try again.');
  assert.equal(state.model, 'fallback-model');
});

test('invalid delta/final payloads throw and unknown events are ignored', () => {
  const state = createStreamState({ model: 'primary-model' });
  assert.throws(
    () => applyStreamEvent(state, event('delta', '{broken')),
    /Invalid delta event/,
  );
  assert.throws(
    () => applyStreamEvent(state, event('final', '{broken')),
    /Invalid final event/,
  );
  assert.throws(
    () => applyStreamEvent(state, event('final', '[]')),
    /Invalid final event/,
  );
  assert.equal(applyStreamEvent(state, event('keepalive', {})), state);
  assert.equal(applyStreamEvent(state, null), state);
});

test('deltas after a terminal event are ignored', () => {
  let state = createStreamState({ model: 'primary-model' });
  state = applyStreamEvent(state, event('final', { reply: 'Done' }));
  const afterFinal = applyStreamEvent(state, event('delta', { text: 'extra' }));
  assert.equal(afterFinal, state);
  assert.equal(afterFinal.text, 'Done');

  let failed = failStream(state, 'boom');
  failed = applyStreamEvent(failed, event('delta', { text: 'extra' }));
  assert.equal(failed.text, '');
  assert.equal(failed.phase, STREAM_PHASE.FAILED);
});
