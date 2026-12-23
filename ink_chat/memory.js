// Local /memory command parsing + diary status display helpers.
// Memory commands are handled locally and never sent to Gemini as chat messages.

const MEMORY_USAGE =
  'Usage: /memory, /memory show, /memory on, /memory off, or /memory clear.';

export function parseMemoryCommand(input) {
  const text = String(input ?? '').trim();
  const match = /^\/memory(?:\s+([\s\S]*))?$/i.exec(text);
  if (!match) return null;

  const rest = String(match[1] ?? '').trim();
  if (!rest) return { type: 'status' };
  const lower = rest.toLowerCase();
  if (lower === 'show') return { type: 'show' };
  if (lower === 'on' || lower === 'off' || lower === 'clear') {
    return { type: 'control', action: lower };
  }
  return { type: 'error', message: `Unknown memory command. ${MEMORY_USAGE}` };
}

function memoryStateLabel(data) {
  if (!data) return 'UNKNOWN';
  if (data.corrupt) return 'CORRUPTED / UNAVAILABLE';
  return data.enabled ? 'ON' : 'OFF';
}

function diaryParts(data) {
  const diary =
    data && typeof data.diary === 'object' && data.diary ? data.diary : {};
  return {
    summary:
      typeof diary.operator_summary === 'string' ? diary.operator_summary : '',
    preferences: Array.isArray(diary.communication_preferences)
      ? diary.communication_preferences
      : [],
    context: Array.isArray(diary.recurring_context)
      ? diary.recurring_context
      : [],
    observations: Array.isArray(diary.recent_observations)
      ? diary.recent_observations
      : [],
  };
}

function usageLine(data) {
  const used = Number.isFinite(Number(data?.char_count))
    ? Number(data.char_count)
    : 0;
  const max = Number.isFinite(Number(data?.max_chars))
    ? Number(data.max_chars)
    : 3000;
  return `Usage: ${used}/${max} chars`;
}

function headerLines(data) {
  const lines = [
    `Memory: ${memoryStateLabel(data)}`,
    `Diary: ${data?.path || 'data/yorha_diary.json'} (local only, not synced)`,
    usageLine(data),
    `Updated: ${data?.updated_at || 'never'}`,
  ];
  if (data?.warning) lines.push(`Warning: ${data.warning}`);
  return lines;
}

export function formatMemoryStatus(data) {
  const { summary, preferences, context, observations } = diaryParts(data);
  const lines = [
    ...headerLines(data),
    `Summary: ${summary || '(none)'}`,
    `Preferences: ${preferences.length} · Context: ${context.length} · Observations: ${observations.length}`,
  ];
  if (preferences.length) lines.push(`Top preference: ${preferences[0]}`);
  if (data?.corrupt) {
    lines.push(
      'Use /memory clear to reset the unreadable diary, or repair the file manually.',
    );
  }
  return lines.join('\n');
}

export function formatMemoryShow(data) {
  const { summary, preferences, context, observations } = diaryParts(data);
  const lines = [...headerLines(data)];
  lines.push('', 'Provisional operator summary:', `  ${summary || '(none)'}`);
  lines.push('', 'Confirmed/repeated communication preferences:');
  if (preferences.length) {
    for (const item of preferences) lines.push(`  - ${item}`);
  } else {
    lines.push('  (none)');
  }
  lines.push('', 'Recurring work context:');
  if (context.length) {
    for (const item of context) lines.push(`  - ${item}`);
  } else {
    lines.push('  (none)');
  }
  lines.push('', 'Recent tentative observations:');
  if (observations.length) {
    for (const item of observations) lines.push(`  - ${item}`);
  } else {
    lines.push('  (none)');
  }
  if (data?.corrupt) {
    lines.push(
      '',
      'The diary file is unreadable; contents above are not loaded. Use /memory clear or repair it manually.',
    );
  }
  return lines.join('\n');
}

export function formatMemoryControlResult(action, data) {
  const path = data?.path || 'data/yorha_diary.json';
  if (action === 'on') {
    return `Memory enabled. Diary: ${path}`;
  }
  if (action === 'off') {
    return `Memory disabled. Existing diary kept at ${path}; use /memory clear to erase it.`;
  }
  if (action === 'clear') {
    return `Memory cleared. Diary contents erased; memory is ${memoryStateLabel(data)}.`;
  }
  return formatMemoryStatus(data);
}
