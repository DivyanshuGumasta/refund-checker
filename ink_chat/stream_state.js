// Pure state machine for one streamed assistant turn.
// Tracks generation phases (generating/retrying/switching), clears incomplete
// output on explicit reset/error events, and keeps the original user message
// so the CLI can restore it when every model fails.

export const STREAM_PHASE = Object.freeze({
  IDLE: 'idle',
  GENERATING: 'generating',
  RETRYING: 'retrying',
  SWITCHING: 'switching',
  COMPLETE: 'complete',
  FAILED: 'failed',
});

const BUSY_PHASES = new Set([
  STREAM_PHASE.GENERATING,
  STREAM_PHASE.RETRYING,
  STREAM_PHASE.SWITCHING,
]);

const DEFAULT_FINAL_REPLY = 'I could not generate a reply. Please try again.';
const DEFAULT_FAILURE = 'Streaming request failed.';

export function createStreamState({
  model = '',
  fallbackModel = '',
  userMessage = '',
} = {}) {
  return {
    phase: STREAM_PHASE.IDLE,
    model: String(model || ''),
    fallbackModel: fallbackModel ? String(fallbackModel) : null,
    previousModel: null,
    attempt: 0,
    maxAttempts: 0,
    delay: 0,
    statusMessage: '',
    text: '',
    resetCount: 0,
    lastResetReason: null,
    failure: null,
    finalPayload: null,
    userMessage: String(userMessage ?? ''),
    done: false,
  };
}

export function isBusy(state) {
  return Boolean(state && BUSY_PHASES.has(state.phase));
}

export function restoredInput(state) {
  return state && typeof state.userMessage === 'string' ? state.userMessage : '';
}

function parseEventData(evt, errorMessage) {
  try {
    return JSON.parse(evt.data);
  } catch {
    throw new Error(errorMessage);
  }
}

function parseOptionalObject(evt) {
  try {
    const payload = JSON.parse(evt.data);
    return payload && typeof payload === 'object' ? payload : {};
  } catch {
    return {};
  }
}

function positiveNumber(value, fallback) {
  const num = Number(value);
  return Number.isFinite(num) && num >= 0 ? num : fallback;
}

function applyStatus(state, payload) {
  const requested = String(payload.state || '');
  const model =
    typeof payload.model === 'string' && payload.model
      ? payload.model
      : state.model;

  if (requested === 'retrying') {
    const attempt = Math.max(1, Math.trunc(positiveNumber(payload.attempt, 1)));
    const maxAttempts = Math.max(
      attempt,
      Math.trunc(positiveNumber(payload.max_attempts, attempt)),
    );
    const delay = positiveNumber(payload.delay, 0);
    return {
      ...state,
      phase: STREAM_PHASE.RETRYING,
      model,
      attempt,
      maxAttempts,
      delay,
      statusMessage:
        typeof payload.message === 'string' && payload.message
          ? payload.message
          : `Retrying ${model} (attempt ${attempt}/${maxAttempts})...`,
      failure: null,
    };
  }

  if (requested === 'switching') {
    const fromModel =
      typeof payload.from_model === 'string' && payload.from_model
        ? payload.from_model
        : state.model;
    return {
      ...state,
      phase: STREAM_PHASE.SWITCHING,
      previousModel: fromModel,
      model,
      attempt: 0,
      maxAttempts: 0,
      delay: 0,
      statusMessage:
        typeof payload.message === 'string' && payload.message
          ? payload.message
          : `Switching to fallback model ${model}...`,
      failure: null,
    };
  }

  const attempt = Math.trunc(positiveNumber(payload.attempt, state.attempt));
  const maxAttempts = Math.trunc(
    positiveNumber(payload.max_attempts, state.maxAttempts),
  );
  return {
    ...state,
    phase: STREAM_PHASE.GENERATING,
    model,
    attempt,
    maxAttempts,
    statusMessage:
      typeof payload.message === 'string' && payload.message
        ? payload.message
        : `Generating with ${model}...`,
    failure: null,
  };
}

export function failStream(state, message) {
  const failure =
    typeof message === 'string' && message.trim()
      ? message.trim()
      : DEFAULT_FAILURE;
  return {
    ...state,
    phase: STREAM_PHASE.FAILED,
    text: '',
    failure,
    finalPayload: null,
    done: true,
    statusMessage: `Failed: ${failure}`,
  };
}

export function applyStreamEvent(state, evt) {
  if (!state || !evt || typeof evt.event !== 'string') return state;

  if (evt.event === 'status') {
    return applyStatus(state, parseOptionalObject(evt));
  }

  if (evt.event === 'delta') {
    if (
      state.phase === STREAM_PHASE.COMPLETE ||
      state.phase === STREAM_PHASE.FAILED
    ) {
      return state;
    }
    const payload = parseEventData(evt, 'Invalid delta event from backend.');
    if (!payload || typeof payload.text !== 'string') return state;
    return {
      ...state,
      phase: STREAM_PHASE.GENERATING,
      text: state.text + payload.text,
      failure: null,
    };
  }

  if (evt.event === 'reset') {
    const payload = parseOptionalObject(evt);
    const message =
      typeof payload.message === 'string' && payload.message
        ? payload.message
        : 'Incomplete response cleared.';
    return {
      ...state,
      phase: STREAM_PHASE.GENERATING,
      text: '',
      resetCount: state.resetCount + 1,
      lastResetReason:
        typeof payload.reason === 'string' && payload.reason
          ? payload.reason
          : null,
      statusMessage: message,
      failure: null,
    };
  }

  if (evt.event === 'final') {
    const payload = parseEventData(evt, 'Invalid final event from backend.');
    if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
      throw new Error('Invalid final event from backend.');
    }
    const reply =
      typeof payload.reply === 'string' && payload.reply
        ? payload.reply
        : DEFAULT_FINAL_REPLY;
    const model =
      typeof payload.model === 'string' && payload.model
        ? payload.model
        : state.model;
    return {
      ...state,
      phase: STREAM_PHASE.COMPLETE,
      model,
      text: reply,
      finalPayload: payload,
      failure: null,
      done: true,
      statusMessage: `Complete with ${model}`,
    };
  }

  if (evt.event === 'error') {
    const payload = parseOptionalObject(evt);
    const message =
      typeof payload.error === 'string' && payload.error
        ? payload.error
        : DEFAULT_FAILURE;
    return failStream(state, message);
  }

  return state;
}
