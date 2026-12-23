// Local /cases and /case command parsing + read-only Case Board models.
// Case commands are handled locally and never sent to Gemini as chat messages.

const CASES_USAGE =
  'Usage: /cases, /cases pending, /cases all, or /cases resolved.';
const CASE_USAGE = 'Usage: /case <ID>';

export function parseCasesCommand(input) {
  const text = String(input ?? '').trim();

  const casesMatch = /^\/cases(?:\s+([\s\S]*))?$/i.exec(text);
  if (casesMatch) {
    const rest = String(casesMatch[1] ?? '').trim();
    if (!rest) return { type: 'list', filter: 'unresolved' };
    const lower = rest.toLowerCase();
    if (['pending', 'unresolved', 'all', 'resolved'].includes(lower)) {
      return { type: 'list', filter: lower };
    }
    return { type: 'error', message: `Unknown case filter. ${CASES_USAGE}` };
  }

  const caseMatch = /^\/case(?:\s+([\s\S]*))?$/i.exec(text);
  if (caseMatch) {
    const rest = String(caseMatch[1] ?? '').trim();
    if (!rest) {
      return { type: 'error', message: `Case ID is required. ${CASE_USAGE}` };
    }
    const parts = rest.split(/\s+/);
    if (parts.length !== 1) {
      return { type: 'error', message: CASE_USAGE };
    }
    return { type: 'detail', id: parts[0] };
  }

  return null;
}

export function filterLabel(filter) {
  switch (String(filter || '').toLowerCase()) {
    case 'pending':
      return 'PENDING';
    case 'all':
      return 'ALL';
    case 'resolved':
      return 'RESOLVED';
    default:
      return 'UNRESOLVED';
  }
}

export function emptyCasesMessage(filter) {
  switch (String(filter || '').toLowerCase()) {
    case 'resolved':
      return 'No resolved refund cases.';
    case 'all':
      return 'No refund cases recorded yet.';
    default:
      return 'No unresolved refund cases.';
  }
}

export function formatValue(value) {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value === 'boolean') return value ? 'yes' : 'no';
  if (Array.isArray(value)) {
    if (!value.length) return '—';
    return value.map((item) => formatValue(item)).join(', ');
  }
  if (typeof value === 'object') {
    try {
      return JSON.stringify(value);
    } catch {
      return String(value);
    }
  }
  return String(value);
}

export function formatAmount(amount, currency) {
  if (amount === null || amount === undefined || amount === '') return '—';
  const code = String(currency || 'INR').toUpperCase();
  return code === 'INR' ? `₹${amount}` : `${code} ${amount}`;
}

export function statusTone(status) {
  const value = String(status || '').toUpperCase();
  if (value === 'PENDING') return 'pending';
  if (value === 'APPROVED') return 'approved';
  if (value === 'REJECTED') return 'rejected';
  return 'unknown';
}

export function buildCaseBoardModel(payload, filter) {
  const cases = Array.isArray(payload?.cases) ? payload.cases : [];
  return {
    title: 'YORHA // CASE BOARD',
    filterLabel: filterLabel(filter),
    count: cases.length,
    meta: `FILTER ${filterLabel(filter)} // ${cases.length} case${cases.length === 1 ? '' : 's'}`,
    emptyMessage: cases.length ? null : emptyCasesMessage(filter),
    entries: cases.map((summary) => {
      const id = formatValue(summary?.id);
      const status = formatValue(summary?.status);
      return {
        id: id === '—' ? 'UNKNOWN ID' : id,
        status,
        tone: statusTone(summary?.status),
        rows: [
          {
            label: 'REQ',
            value: [
              formatValue(summary?.product),
              formatAmount(summary?.amount, summary?.currency),
              summary?.payment_method
                ? String(summary.payment_method).toUpperCase()
                : '—',
            ].join(' · '),
          },
          {
            label: 'DATE',
            value: `Purchased ${formatValue(summary?.purchase_date)} · Updated ${formatValue(summary?.last_update)}`,
          },
          {
            label: 'STATUS',
            value: status,
            tone: statusTone(summary?.status),
          },
          {
            label: 'NEXT',
            value: formatValue(summary?.outstanding_action),
          },
        ],
      };
    }),
  };
}

function formatHistoryEntry(note) {
  if (note === null || note === undefined) return '—';
  if (typeof note !== 'object' || Array.isArray(note)) return formatValue(note);
  const keys = Object.keys(note);
  if (!keys.length) return '—';
  return keys
    .map((key) => `${key.replace(/_/g, ' ')}: ${formatValue(note[key])}`)
    .join(' · ');
}

function formatEmailNotification(entry) {
  if (entry === null || entry === undefined) return '—';
  if (typeof entry !== 'object' || Array.isArray(entry)) return formatValue(entry);
  const parts = [];
  if (entry.kind) parts.push(String(entry.kind));
  if (entry.status) parts.push(String(entry.status).toUpperCase());
  if (entry.recipient) parts.push(String(entry.recipient));
  if (entry.timestamp) parts.push(String(entry.timestamp));
  if (entry.provider_id) parts.push(`id ${entry.provider_id}`);
  if (entry.error) parts.push(`error: ${entry.error}`);
  return parts.length ? parts.join(' · ') : formatValue(entry);
}

export function buildCaseDetailModel(payload) {
  const record =
    payload && typeof payload.record === 'object' && payload.record
      ? payload.record
      : {};
  const summary =
    payload && typeof payload.summary === 'object' && payload.summary
      ? payload.summary
      : {};
  const manager =
    record.manager_review &&
    typeof record.manager_review === 'object' &&
    !Array.isArray(record.manager_review)
      ? record.manager_review
      : null;

  const requestRows = [
    { label: 'ID', value: formatValue(record.id ?? summary.id) },
    { label: 'PRODUCT', value: formatValue(record.product) },
    { label: 'AMOUNT', value: formatAmount(record.amount, record.currency) },
    { label: 'PAYMENT', value: formatValue(record.payment_method) },
    { label: 'PURCHASED', value: formatValue(record.purchase_date) },
    { label: 'REQUESTED', value: formatValue(record.request_date) },
    {
      label: 'DAYS SINCE PURCHASE',
      value: formatValue(record.days_since_purchase),
    },
    { label: 'BILL SHOWN', value: formatValue(record.bill_shown) },
    { label: 'OPENED', value: formatValue(record.opened) },
    { label: 'CUSTOMER REASON', value: formatValue(record.customer_reason) },
    { label: 'CUSTOMER EMAIL', value: formatValue(record.customer_email) },
    { label: 'CREATED', value: formatValue(record.created_at) },
    { label: 'UPDATED', value: formatValue(record.updated_at) },
    {
      label: 'OUTSTANDING',
      value: formatValue(summary.outstanding_action),
      tone: statusTone(summary.status),
    },
  ];

  const sopRows = [{ label: 'DECISION', value: formatValue(record.decision) }];
  if (Array.isArray(record.reasons) && record.reasons.length) {
    for (const reason of record.reasons) {
      sopRows.push({ label: 'REASON', value: formatValue(reason) });
    }
  } else {
    sopRows.push({ label: 'REASONS', value: '—' });
  }
  if (Array.isArray(record.checks) && record.checks.length) {
    for (const check of record.checks) {
      const passed = check && typeof check === 'object' ? check.passed : null;
      const label =
        passed === true ? '[PASS]' : passed === false ? '[FAIL]' : 'CHECK';
      sopRows.push({
        label,
        value: formatValue(check && typeof check === 'object' ? check.message : check),
        tone: passed === false ? 'fail' : passed === true ? 'pass' : undefined,
      });
    }
  } else {
    sopRows.push({ label: 'CHECKS', value: '—' });
  }
  sopRows.push({ label: 'ACTION', value: formatValue(record.action) });
  sopRows.push({ label: 'PAYMENT NOTE', value: formatValue(record.payment_note) });
  sopRows.push({ label: 'SOP SOURCE', value: formatValue(record.sop_source) });
  sopRows.push({ label: 'MODEL', value: formatValue(record.model) });

  let managerRows = [];
  if (!manager) {
    managerRows = [{ label: '', value: 'No manager review recorded.' }];
  } else {
    const managerOrder = [
      'status',
      'requested_at',
      'updated_at',
      'decided_at',
      'approved_at',
      'denied_at',
      'last_outcome',
      'details',
      'requested_info',
      'evidence',
      'sop_override_blocked',
    ];
    const managerKnown = new Set([...managerOrder, 'notes']);
    for (const key of managerOrder) {
      if (Object.prototype.hasOwnProperty.call(manager, key)) {
        managerRows.push({
          label: key.replace(/_/g, ' ').toUpperCase(),
          value: formatValue(manager[key]),
        });
      }
    }
    if (Object.prototype.hasOwnProperty.call(manager, 'notes')) {
      const notes = Array.isArray(manager.notes) ? manager.notes : [];
      managerRows.push({
        label: 'NOTES',
        value: `${notes.length} recorded`,
      });
    }
    for (const key of Object.keys(manager)) {
      if (managerKnown.has(key)) continue;
      managerRows.push({
        label: key.replace(/_/g, ' ').toUpperCase(),
        value: formatValue(manager[key]),
      });
    }
    if (!managerRows.length) {
      managerRows = [{ label: '', value: 'No manager review fields recorded.' }];
    }
  }

  const notes = manager && Array.isArray(manager.notes) ? manager.notes : [];
  const historyRows = notes.map((note, index) => ({
    label: `#${index + 1}`,
    value: formatHistoryEntry(note),
  }));
  const emailNotifications = Array.isArray(record.email_notifications)
    ? record.email_notifications
    : [];
  const emailRows = emailNotifications.map((entry, index) => ({
    label: `#${index + 1}`,
    value: formatEmailNotification(entry),
    tone:
      entry && typeof entry === 'object'
        ? entry.status === 'sent'
          ? 'pass'
          : entry.status === 'failed'
            ? 'fail'
            : undefined
        : undefined,
  }));

  const knownTop = new Set([
    'id',
    'created_at',
    'updated_at',
    'product',
    'customer_reason',
    'customer_email',
    'purchase_date',
    'request_date',
    'days_since_purchase',
    'bill_shown',
    'opened',
    'amount',
    'currency',
    'payment_method',
    'decision',
    'reasons',
    'checks',
    'action',
    'payment_note',
    'sop_source',
    'model',
    'manager_review',
    'email_notifications',
  ]);
  const additionalRows = Object.keys(record)
    .filter((key) => !knownTop.has(key))
    .map((key) => ({
      label: key.replace(/_/g, ' ').toUpperCase(),
      value: formatValue(record[key]),
    }));

  const sections = [
    { title: 'REQUEST', rows: requestRows },
    { title: 'SOP CHECKS & DECISION', rows: sopRows },
    { title: 'MANAGER REVIEW', rows: managerRows },
    {
      title: 'RECORDED HISTORY',
      rows: historyRows,
      emptyText: 'No recorded history.',
    },
    {
      title: 'EMAIL NOTIFICATIONS',
      rows: emailRows,
      emptyText: 'No email notifications recorded.',
    },
  ];
  if (additionalRows.length) {
    sections.push({ title: 'ADDITIONAL RECORD FIELDS', rows: additionalRows });
  }

  return {
    title: 'YORHA // CASE RECORD',
    id: formatValue(record.id ?? summary.id),
    status: formatValue(summary.status),
    tone: statusTone(summary.status),
    sections,
  };
}
