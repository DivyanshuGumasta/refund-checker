import test from 'node:test';
import assert from 'node:assert/strict';
import {
  formatManagerEmailChanged,
  formatManagerEmailStatus,
  parseManagerEmailCommand,
} from './email.js';

test('non-manager-email messages are not intercepted', () => {
  assert.equal(parseManagerEmailCommand('hello'), null);
  assert.equal(parseManagerEmailCommand('/help'), null);
  assert.equal(parseManagerEmailCommand('/change_manager_emailx'), null);
  assert.equal(parseManagerEmailCommand('/manager_email'), null);
  assert.equal(parseManagerEmailCommand(''), null);
});

test('/change_manager_email commands parse locally', () => {
  assert.deepEqual(parseManagerEmailCommand('/change_manager_email'), {
    type: 'show',
  });
  assert.deepEqual(parseManagerEmailCommand('  /CHANGE_MANAGER_EMAIL   '), {
    type: 'show',
  });
  assert.deepEqual(
    parseManagerEmailCommand('/change_manager_email manager@example.com'),
    { type: 'set', email: 'manager@example.com' },
  );
  assert.deepEqual(parseManagerEmailCommand('/change_manager_email RESET'), {
    type: 'reset',
  });
  assert.equal(
    parseManagerEmailCommand('/change_manager_email one@example.com two@example.com')
      .type,
    'error',
  );
});

test('manager email status displays configured and fallback sources', () => {
  const saved = formatManagerEmailStatus({
    manager_email: 'boss@example.com',
    source: 'saved',
    configured: true,
    path: 'data/email_settings.json',
    warning: null,
  });
  assert.match(saved, /Manager email: boss@example\.com/);
  assert.match(saved, /Source: saved settings/);
  assert.match(saved, /Settings file: data\/email_settings\.json/);
  assert.match(saved, /\/change_manager_email <email>/);

  const env = formatManagerEmailStatus({
    manager_email: 'manager@example.com',
    source: 'environment',
    configured: true,
    path: 'data/email_settings.json',
  });
  assert.match(env, /Source: MANAGER_MAIL/);

  const missing = formatManagerEmailStatus({
    manager_email: null,
    source: 'none',
    configured: false,
    path: 'data/email_settings.json',
    warning: 'MANAGER_MAIL is not a valid email address.',
  });
  assert.match(missing, /Manager email: \(not configured\)/);
  assert.match(missing, /Warning: MANAGER_MAIL is not a valid email address\./);
  assert.match(missing, /Set MANAGER_MAIL in \.env/);
});

test('manager email change results distinguish updates and resets', () => {
  const data = {
    manager_email: 'boss@example.com',
    source: 'saved',
    configured: true,
    path: 'data/email_settings.json',
  };
  assert.match(
    formatManagerEmailChanged('set', data),
    /Manager email updated\./,
  );
  assert.match(
    formatManagerEmailChanged('reset', data),
    /Manager email reset to the MANAGER_MAIL default\./,
  );
});
