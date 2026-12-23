import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildCaseBoardModel,
  buildCaseDetailModel,
  emptyCasesMessage,
  filterLabel,
  formatAmount,
  formatValue,
  parseCasesCommand,
  statusTone,
} from './cases.js';

test('non-case messages are not intercepted', () => {
  assert.equal(parseCasesCommand('hello'), null);
  assert.equal(parseCasesCommand('/caseworker'), null);
  assert.equal(parseCasesCommand('/casesx'), null);
  assert.equal(parseCasesCommand('/help'), null);
  assert.equal(parseCasesCommand(''), null);
});

test('/cases parses the supported local filters', () => {
  assert.deepEqual(parseCasesCommand('/cases'), {
    type: 'list',
    filter: 'unresolved',
  });
  assert.deepEqual(parseCasesCommand('  /CASES   '), {
    type: 'list',
    filter: 'unresolved',
  });
  assert.deepEqual(parseCasesCommand('/cases pending'), {
    type: 'list',
    filter: 'pending',
  });
  assert.deepEqual(parseCasesCommand('/cases all'), {
    type: 'list',
    filter: 'all',
  });
  assert.deepEqual(parseCasesCommand('/cases resolved'), {
    type: 'list',
    filter: 'resolved',
  });
  assert.equal(parseCasesCommand('/cases unknown').type, 'error');
  assert.equal(parseCasesCommand('/cases all extra').type, 'error');
});

test('/case requires exactly one ID', () => {
  assert.deepEqual(parseCasesCommand('/case RF-20261222-ABAA84'), {
    type: 'detail',
    id: 'RF-20261222-ABAA84',
  });
  assert.deepEqual(parseCasesCommand('  /CASE   RF-1  '), {
    type: 'detail',
    id: 'RF-1',
  });
  assert.equal(parseCasesCommand('/case').type, 'error');
  assert.equal(parseCasesCommand('/case RF-1 extra').type, 'error');
});

test('format helpers handle missing and boolean values without inventing data', () => {
  assert.equal(formatValue(null), '—');
  assert.equal(formatValue(undefined), '—');
  assert.equal(formatValue(''), '—');
  assert.equal(formatValue(true), 'yes');
  assert.equal(formatValue(false), 'no');
  assert.equal(formatValue(['a', 'b']), 'a, b');
  assert.equal(formatAmount(650), '₹650');
  assert.equal(formatAmount(null), '—');
  assert.equal(formatAmount(10, 'USD'), 'USD 10');
  assert.equal(filterLabel('resolved'), 'RESOLVED');
  assert.equal(emptyCasesMessage('unresolved'), 'No unresolved refund cases.');
  assert.equal(emptyCasesMessage('resolved'), 'No resolved refund cases.');
  assert.equal(emptyCasesMessage('all'), 'No refund cases recorded yet.');
  assert.equal(statusTone('PENDING'), 'pending');
  assert.equal(statusTone('APPROVED'), 'approved');
  assert.equal(statusTone('REJECTED'), 'rejected');
  assert.equal(statusTone('weird'), 'unknown');
});

test('case board model renders compact summaries and an empty state', () => {
  const empty = buildCaseBoardModel({ cases: [] }, 'resolved');
  assert.equal(empty.title, 'YORHA // CASE BOARD');
  assert.equal(empty.emptyMessage, 'No resolved refund cases.');
  assert.deepEqual(empty.entries, []);

  const model = buildCaseBoardModel(
    {
      cases: [
        {
          id: 'RF-20261222-ABAA84',
          product: 'masala chai',
          amount: 650,
          currency: 'INR',
          payment_method: 'upi',
          purchase_date: '2026-12-22',
          status: 'PENDING',
          last_update: '2026-12-22T00:33:31+05:30',
          outstanding_action: 'Manager approval',
        },
      ],
    },
    'pending',
  );
  assert.equal(model.meta, 'FILTER PENDING // 1 case');
  assert.equal(model.entries.length, 1);
  const entry = model.entries[0];
  assert.equal(entry.id, 'RF-20261222-ABAA84');
  assert.equal(entry.tone, 'pending');
  const byLabel = Object.fromEntries(entry.rows.map((row) => [row.label, row.value]));
  assert.match(byLabel.REQ, /masala chai · ₹650 · UPI/);
  assert.match(byLabel.DATE, /Purchased 2026-12-22/);
  assert.equal(byLabel.STATUS, 'PENDING');
  assert.equal(byLabel.NEXT, 'Manager approval');
});

test('case detail model shows full record, SOP checks, manager review, and history', () => {
  const record = {
    id: 'RF-20261222-ABAA84',
    created_at: '2026-12-22T00:33:31+05:30',
    updated_at: '2026-12-22T01:00:00+05:30',
    product: 'masala chai',
    customer_reason: 'Too salty',
    customer_email: 'customer@example.com',
    purchase_date: '2026-12-22',
    request_date: '2026-12-22',
    days_since_purchase: 0,
    bill_shown: true,
    opened: false,
    amount: 650,
    currency: 'INR',
    payment_method: 'upi',
    decision: 'Ask manager',
    reasons: ['Amount ₹650 requires manager approval.'],
    checks: [
      { passed: true, message: 'Within 7-day refund window.' },
      { passed: false, message: 'Manager approval pending.' },
    ],
    action: 'Wait for manager approval.',
    payment_note: 'Refunds are paid the same way the customer paid.',
    sop_source: 'Cafe refund SOP.pdf',
    model: 'gemini-3.8-flash',
    manager_review: {
      status: 'pending',
      requested_at: '2026-12-22T00:33:31+05:30',
      updated_at: '2026-12-22T01:00:00+05:30',
      decided_at: null,
      details: null,
      requested_info: 'bill copy',
      evidence: null,
      notes: [
        {
          at: '2026-12-22T01:00:00+05:30',
          outcome: 'needs_info',
          details: 'Asked for bill copy',
          requested_info: 'bill copy',
          evidence: 'The manager asked for the bill copy.',
        },
      ],
    },
    email_notifications: [
      {
        kind: 'manager_pending',
        recipient: 'manager@example.com',
        status: 'sent',
        timestamp: '2026-12-22T00:33:32+05:30',
        error: null,
        provider_id: 'msg_123',
      },
    ],
    custom_field: 'preserved',
  };
  const model = buildCaseDetailModel({
    record,
    summary: {
      id: record.id,
      status: 'PENDING',
      outstanding_action: 'Additional information required: bill copy',
    },
  });
  assert.equal(model.id, 'RF-20261222-ABAA84');
  assert.equal(model.status, 'PENDING');
  assert.equal(model.tone, 'pending');
  const sections = Object.fromEntries(model.sections.map((s) => [s.title, s]));
  const request = Object.fromEntries(
    sections.REQUEST.rows.map((row) => [row.label, row.value]),
  );
  assert.equal(request.PRODUCT, 'masala chai');
  assert.equal(request.AMOUNT, '₹650');
  assert.equal(request['BILL SHOWN'], 'yes');
  assert.equal(request.OPENED, 'no');
  assert.equal(request['CUSTOMER REASON'], 'Too salty');
  assert.equal(request['CUSTOMER EMAIL'], 'customer@example.com');
  assert.equal(request.OUTSTANDING, 'Additional information required: bill copy');

  const sop = sections['SOP CHECKS & DECISION'].rows;
  assert.ok(sop.some((row) => row.label === '[PASS]' && row.tone === 'pass'));
  assert.ok(sop.some((row) => row.label === '[FAIL]' && row.tone === 'fail'));
  assert.ok(sop.some((row) => row.label === 'REASON'));

  const manager = Object.fromEntries(
    sections['MANAGER REVIEW'].rows.map((row) => [row.label, row.value]),
  );
  assert.equal(manager.STATUS, 'pending');
  assert.equal(manager['REQUESTED INFO'], 'bill copy');
  assert.equal(manager.NOTES, '1 recorded');

  const history = sections['RECORDED HISTORY'].rows;
  assert.equal(history.length, 1);
  assert.match(history[0].value, /outcome: needs_info/);
  assert.match(history[0].value, /requested info: bill copy/);

  const emailRows = sections['EMAIL NOTIFICATIONS'].rows;
  assert.equal(emailRows.length, 1);
  assert.match(emailRows[0].value, /manager_pending · SENT/);
  assert.match(emailRows[0].value, /manager@example\.com/);
  assert.match(emailRows[0].value, /id msg_123/);
  assert.equal(emailRows[0].tone, 'pass');

  assert.equal(sections['ADDITIONAL RECORD FIELDS'].rows[0].label, 'CUSTOM FIELD');
  assert.equal(
    sections['ADDITIONAL RECORD FIELDS'].rows[0].value,
    'preserved',
  );
});

test('case detail model handles missing manager review and history explicitly', () => {
  const model = buildCaseDetailModel({
    record: { id: 'RF-OLD', decision: 'Approve', amount: 200 },
    summary: { status: 'APPROVED' },
  });
  const sections = Object.fromEntries(model.sections.map((s) => [s.title, s]));
  assert.equal(
    sections['MANAGER REVIEW'].rows[0].value,
    'No manager review recorded.',
  );
  assert.equal(sections['RECORDED HISTORY'].rows.length, 0);
  assert.equal(
    sections['RECORDED HISTORY'].emptyText,
    'No recorded history.',
  );
  assert.equal(sections['EMAIL NOTIFICATIONS'].rows.length, 0);
  assert.equal(
    sections['EMAIL NOTIFICATIONS'].emptyText,
    'No email notifications recorded.',
  );
  const request = Object.fromEntries(
    sections.REQUEST.rows.map((row) => [row.label, row.value]),
  );
  assert.equal(request.PRODUCT, '—');
  assert.equal(request.AMOUNT, '₹200');
});
