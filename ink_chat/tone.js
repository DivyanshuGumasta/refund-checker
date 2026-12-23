// Local /tone command parsing and display helpers.
// Tone is a style-only preference; commands are handled locally and never sent
// to Gemini as chat messages.

export const DEFAULT_TONE = Object.freeze({
  id: 'default',
  name: 'Default',
  description:
    'Composed, intelligent, slightly dry, observant, and witty when appropriate.',
  custom: false,
  custom_description: null,
});

const TONE_USAGE =
  'Usage: /tone, /tone list, /tone <name>, /tone custom <description>, or /tone reset.';

export function parseToneCommand(input) {
  const text = String(input ?? '').trim();
  const match = /^\/tone(?:\s+([\s\S]*))?$/i.exec(text);
  if (!match) return null;

  const rest = String(match[1] ?? '').trim();
  if (!rest) return { type: 'show' };

  const lower = rest.toLowerCase();
  if (lower === 'list') return { type: 'list' };
  if (lower === 'custom') {
    return {
      type: 'error',
      message: 'Custom tone needs a description. Usage: /tone custom <description>',
    };
  }

  const customMatch = /^custom\s+([\s\S]+)$/i.exec(rest);
  if (customMatch) {
    const description = customMatch[1].trim();
    if (!description) {
      return {
        type: 'error',
        message: 'Custom tone needs a description. Usage: /tone custom <description>',
      };
    }
    return { type: 'custom', description };
  }

  if (/\s/.test(rest)) {
    return { type: 'error', message: `Unknown tone command. ${TONE_USAGE}` };
  }

  const tone = lower === 'reset' ? 'default' : lower;
  return { type: 'set', tone };
}

function toneDetails(tone) {
  if (!tone) return '';
  if (tone.custom && tone.custom_description) {
    return ` — ${tone.custom_description}`;
  }
  return tone.description ? ` — ${tone.description}` : '';
}

function formatAvailable(current, available) {
  const currentId = current?.id || 'default';
  const lines = ['Available personalities:'];
  const entries = Array.isArray(available) ? available : [];
  for (const tone of entries) {
    const active = tone.id === currentId ? ' (active)' : '';
    lines.push(`  ${tone.id} — ${tone.description || ''}${active}`.trimEnd());
  }
  lines.push('  custom <description> — define a custom style for this session');
  return lines;
}

export function formatToneShow(current, available) {
  const active = current || DEFAULT_TONE;
  const lines = [
    `Current personality: ${active.name}${toneDetails(active)}`,
    '',
    ...formatAvailable(active, available),
    '',
    'Use /tone <name>, /tone custom <description>, or /tone reset.',
  ];
  return lines.join('\n');
}

export function formatToneList(current, available) {
  const active = current || DEFAULT_TONE;
  return [
    ...formatAvailable(active, available),
    '',
    `Active: ${active.name}${toneDetails(active)}`,
  ].join('\n');
}

export function toneChangedMessage(tone) {
  const active = tone || DEFAULT_TONE;
  return `Personality changed: ${active.name}`;
}

export function toneHeaderLabel(tone) {
  const active = tone || DEFAULT_TONE;
  return active.name || 'Default';
}
