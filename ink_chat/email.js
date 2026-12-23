// Local /change_manager_email command parsing and display helpers.
// Manager email commands are handled locally and never sent to Gemini.

const MANAGER_EMAIL_USAGE =
  'Usage: /change_manager_email, /change_manager_email <email>, or /change_manager_email reset.';

export function parseManagerEmailCommand(input) {
  const text = String(input ?? '').trim();
  const match = /^\/change_manager_email(?:\s+([\s\S]*))?$/i.exec(text);
  if (!match) return null;

  const rest = String(match[1] ?? '').trim();
  if (!rest) return { type: 'show' };
  if (rest.toLowerCase() === 'reset') return { type: 'reset' };
  if (/\s/.test(rest)) {
    return {
      type: 'error',
      message: `Enter one email address. ${MANAGER_EMAIL_USAGE}`,
    };
  }
  return { type: 'set', email: rest };
}

function sourceLabel(source) {
  switch (String(source || '').toLowerCase()) {
    case 'saved':
      return 'saved settings';
    case 'environment':
      return 'MANAGER_MAIL';
    default:
      return 'not configured';
  }
}

export function formatManagerEmailStatus(data) {
  const email = data?.manager_email || '(not configured)';
  const lines = [
    `Manager email: ${email}`,
    `Source: ${sourceLabel(data?.source)}`,
    `Settings file: ${data?.path || 'data/email_settings.json'}`,
  ];
  if (data?.warning) lines.push(`Warning: ${data.warning}`);
  if (data?.configured) {
    lines.push(
      'Use /change_manager_email <email> to change it or /change_manager_email reset to use MANAGER_MAIL.',
    );
  } else {
    lines.push(
      'Set MANAGER_MAIL in .env or use /change_manager_email <email>.',
    );
  }
  return lines.join('\n');
}

export function formatManagerEmailChanged(action, data) {
  const heading =
    action === 'reset'
      ? 'Manager email reset to the MANAGER_MAIL default.'
      : 'Manager email updated.';
  return `${heading}\n${formatManagerEmailStatus(data)}`;
}
