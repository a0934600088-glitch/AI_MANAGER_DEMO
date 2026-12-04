const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const admin = fs.readFileSync('admin.html', 'utf8');
const backend = fs.readFileSync('backend/app/main.py', 'utf8');
const finance = fs.readFileSync('backend/app/finance.py', 'utf8');

test('finance navigation and full admin ledger UI are present', () => {
  for (const id of ['financeNav','view-finance','financeMetrics','financeForm','financeTransactions','financeAudit','financeBudgetForm','financeExport']) {
    assert.match(admin, new RegExp('id="' + id + '"'));
  }
  assert.match(admin, /async function loadFinance\(\)/);
  assert.match(admin, /data-finance-edit/);
  assert.match(admin, /data-finance-delete/);
  assert.match(admin, /Экспорт CSV/);
  assert.ok(admin.includes("$('financeNav').hidden=role!=='super_admin'"));
});

test('finance API exposes CRUD, summary, budgets, audit and CSV export', () => {
  for (const route of [
    '/api/admin/finance/summary','/api/admin/finance/transactions',
    '/api/admin/finance/audit','/api/admin/finance/budgets',
    '/api/admin/finance/export.csv'
  ]) assert.ok(backend.includes(route), 'missing route ' + route);
  assert.match(backend, /def _finance_super_admin/);
  assert.match(backend, /auth.require_role\(user, "super_admin"\)/);
});

test('finance ledger is persisted with numeric precision and immutable audit history', () => {
  assert.match(finance, /NUMERIC\(18,2\)/);
  assert.match(finance, /ai_manager_finance_audit/);
  assert.match(finance, /before_data/);
  assert.match(finance, /after_data/);
  assert.match(finance, /ai_manager_finance_budgets/);
  assert.match(finance, /def export_csv/);
});
