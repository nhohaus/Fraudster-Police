export const money = (v: unknown) =>
  v === null || v === undefined || v === '' ? '' :
    Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })

export type Severity = 'high' | 'med' | 'low'
export const severity = (weight: number): Severity => (weight >= 25 ? 'high' : weight >= 15 ? 'med' : 'low')
export const severityLabel: Record<Severity, string> = { high: 'Strong', med: 'Medium', low: 'Weak' }

export const roleLabel: Record<string, string> = {
  preparer: 'keyed entries', approver: 'approved entries', named: 'named directly', claimant: 'claimant',
  payee: 'on payroll', sales_rep: 'sales rep',
}

export const sourceLabel = (s: string) => ({
  'Accounts Payable': 'Supplier invoice', 'Cash Disbursements': 'Supplier payment', 'Expense Claims': 'Expense claim',
  Payroll: 'Payslip', Sales: 'Sales invoice', General: 'Manual journal', Inventory: 'Inventory', 'Cash Receipts': 'Customer receipt',
}[s] ?? s)
