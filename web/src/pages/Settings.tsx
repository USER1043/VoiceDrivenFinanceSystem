import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type FormEvent, useEffect, useState } from 'react'
import { api, type Account, type AccountKind, type Category, type Kind, type Me, type PushConfig } from '../api'
import { currentSubscription, disablePush, enablePush, pushSupport } from '../push'
import AdminPanel from './AdminPanel'
import { useAccounts, useCategories, useSaveAccount, useSaveCategory } from '../queries'
import { setSpeakingEnabled, speakingEnabled } from '../voice'

const ACCOUNT_KINDS: AccountKind[] = ['upi', 'cash', 'card', 'bank']

function AccountRow({ account }: { account: Account }) {
  const save = useSaveAccount()
  const [name, setName] = useState(account.name)
  return (
    <li className="settings-row">
      <input aria-label="Account name" value={name} onChange={(e) => setName(e.target.value)} disabled={account.archived} />
      <span className="muted small">{account.kind.toUpperCase()}</span>
      {name.trim() && name !== account.name && (
        <button className="secondary" onClick={() => save.mutate({ id: account.id, data: { name: name.trim() } })}>
          Rename
        </button>
      )}
      {account.is_default ? (
        <span className="badge">Default</span>
      ) : account.archived ? (
        <button className="secondary" onClick={() => save.mutate({ id: account.id, data: { archived: false } })}>
          Restore
        </button>
      ) : (
        <>
          <button className="secondary" onClick={() => save.mutate({ id: account.id, data: { is_default: true } })}>
            Make default
          </button>
          <button className="secondary" onClick={() => save.mutate({ id: account.id, data: { archived: true } })}>
            Archive
          </button>
        </>
      )}
      {save.isError && <p className="error">{save.error.message}</p>}
    </li>
  )
}

function Accounts() {
  const accounts = useAccounts()
  const save = useSaveAccount()
  const [name, setName] = useState('')
  const [kind, setKind] = useState<AccountKind>('bank')

  function add(event: FormEvent) {
    event.preventDefault()
    save.mutate({ data: { name: name.trim(), kind } }, { onSuccess: () => setName('') })
  }

  return (
    <section className="card">
      <h2>Accounts</h2>
      <ul className="settings-list">
        {accounts.data?.map((a) => <AccountRow key={a.id} account={a} />)}
      </ul>
      <form className="settings-row" onSubmit={add}>
        <input placeholder="New account, e.g. HDFC" value={name} onChange={(e) => setName(e.target.value)} />
        <select aria-label="Account type" value={kind} onChange={(e) => setKind(e.target.value as AccountKind)}>
          {ACCOUNT_KINDS.map((k) => (
            <option key={k} value={k}>
              {k.toUpperCase()}
            </option>
          ))}
        </select>
        <button type="submit" className="secondary" disabled={!name.trim() || save.isPending}>
          Add
        </button>
      </form>
      {save.isError && <p className="error">{save.error.message}</p>}
    </section>
  )
}

function CategoryRow({ category, nested }: { category: Category; nested?: boolean }) {
  const save = useSaveCategory()
  const [open, setOpen] = useState(false)
  const [name, setName] = useState(category.name)
  const [aliases, setAliases] = useState(category.aliases.join(', '))

  function submit(event: FormEvent) {
    event.preventDefault()
    const list = aliases.split(',').map((a) => a.trim()).filter(Boolean)
    save.mutate({ id: category.id, data: { name: name.trim(), aliases: list } }, { onSuccess: () => setOpen(false) })
  }

  return (
    <li className={nested ? 'nested' : ''}>
      <button type="button" className="row-button" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className={category.archived ? 'muted' : ''}>
          {category.name}
          {category.archived && ' (archived)'}
        </span>
        <span className="muted small truncate">{category.aliases.join(', ')}</span>
      </button>
      {open && (
        <form className="form inline-form" onSubmit={submit}>
          <label className="field">
            <span>Name</span>
            <input value={name} onChange={(e) => setName(e.target.value)} required />
          </label>
          <label className="field">
            <span>Words you say for it (comma separated)</span>
            <input value={aliases} onChange={(e) => setAliases(e.target.value)} placeholder="chai, coffee" />
          </label>
          {save.isError && <p className="error">{save.error.message}</p>}
          <div className="field-row">
            <button type="submit" disabled={save.isPending}>
              Save
            </button>
            <button
              type="button"
              className="secondary"
              onClick={() => save.mutate({ id: category.id, data: { archived: !category.archived } })}
            >
              {category.archived ? 'Restore' : 'Archive'}
            </button>
          </div>
        </form>
      )}
    </li>
  )
}

function Categories() {
  const categories = useCategories()
  const save = useSaveCategory()
  const [kind, setKind] = useState<Kind>('expense')
  const [name, setName] = useState('')
  const [parentId, setParentId] = useState('')
  const all = categories.data ?? []
  const parents = all.filter((c) => c.kind === kind && c.parent_id === null)

  function add(event: FormEvent) {
    event.preventDefault()
    save.mutate(
      { data: { name: name.trim(), kind, parent_id: parentId ? Number(parentId) : null } },
      { onSuccess: () => setName('') },
    )
  }

  return (
    <section className="card">
      <div className="card-head">
        <h2>Categories</h2>
        <div className="segmented small" role="radiogroup" aria-label="Category type">
          {(['expense', 'income'] as const).map((k) => (
            <button key={k} type="button" role="radio" aria-checked={kind === k} className={kind === k ? 'active' : ''} onClick={() => { setKind(k); setParentId('') }}>
              {k === 'expense' ? 'Expense' : 'Income'}
            </button>
          ))}
        </div>
      </div>
      <ul className="settings-list">
        {parents.map((p) => [
          <CategoryRow key={p.id} category={p} />,
          ...all.filter((c) => c.parent_id === p.id).map((c) => <CategoryRow key={c.id} category={c} nested />),
        ])}
      </ul>
      <form className="settings-row" onSubmit={add}>
        <input placeholder="New category" value={name} onChange={(e) => setName(e.target.value)} />
        <select aria-label="Inside" value={parentId} onChange={(e) => setParentId(e.target.value)}>
          <option value="">Top level</option>
          {parents.filter((p) => !p.archived).map((p) => (
            <option key={p.id} value={p.id}>
              Inside {p.name}
            </option>
          ))}
        </select>
        <button type="submit" className="secondary" disabled={!name.trim() || save.isPending}>
          Add
        </button>
      </form>
      {save.isError && <p className="error">{save.error.message}</p>}
    </section>
  )
}

function VoiceSettings() {
  const [speakOn, setSpeakOn] = useState(speakingEnabled)
  return (
    <section className="card">
      <h2>Voice</h2>
      <label className="toggle">
        <input
          type="checkbox"
          checked={speakOn}
          onChange={(e) => {
            setSpeakingEnabled(e.target.checked)
            setSpeakOn(e.target.checked)
          }}
        />
        Read results aloud
      </label>
      <p className="muted small">
        Voice uses Groq speech-to-text when a key is configured on the server, otherwise your browser's own
        speech recognition. Teach it your words under Categories.
      </p>
    </section>
  )
}

function Reminders() {
  const config = useQuery({ queryKey: ['push-config'], queryFn: () => api.get<PushConfig>('/push/config') })
  const support = pushSupport()
  const [on, setOn] = useState<boolean | null>(null)
  const [note, setNote] = useState('')
  useEffect(() => {
    void currentSubscription().then((s) => setOn(Boolean(s)))
  }, [])

  const toggle = useMutation({
    mutationFn: async () => {
      if (on) await disablePush()
      else await enablePush(config.data?.public_key ?? '')
    },
    onSuccess: () => {
      setOn(!on)
      setNote('')
    },
  })
  const test = useMutation({
    mutationFn: () => api.post<{ delivered: number }>('/push/test'),
    onSuccess: (out) => setNote(out.delivered ? 'Sent. It should appear in a few seconds.' : 'No device received it.'),
  })

  return (
    <section className="card">
      <h2>Bill reminders</h2>
      {config.data && !config.data.enabled ? (
        <p className="muted small">Notifications aren't set up on this server yet (see docs/DEPLOY.md, section 9).</p>
      ) : support === 'needs-install' ? (
        <p className="muted small">On iPhone, add VoxFin to your Home Screen (Share → Add to Home Screen) and open it from there to turn on reminders.</p>
      ) : support === 'unsupported' ? (
        <p className="muted small">This browser can't show notifications.</p>
      ) : (
        <>
          <p className="muted small">Get a notification on this device before a bill is due. Turn it on for each phone you use.</p>
          <div className="field-row">
            <button type="button" className={on ? 'secondary' : undefined} onClick={() => toggle.mutate()} disabled={on === null || toggle.isPending || !config.data}>
              {on ? 'Turn off on this device' : 'Turn on notifications'}
            </button>
            {on && (
              <button type="button" className="secondary" onClick={() => test.mutate()} disabled={test.isPending}>
                Send a test
              </button>
            )}
          </div>
        </>
      )}
      {note && <p className="muted small">{note}</p>}
      {(toggle.isError || test.isError) && <p className="error">{(toggle.error ?? test.error)?.message}</p>}
    </section>
  )
}

function AccountSection({ me }: { me: Me }) {
  const client = useQueryClient()
  const [open, setOpen] = useState(false)
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [done, setDone] = useState(false)
  const logout = useMutation({
    mutationFn: () => api.post('/auth/logout'),
    onSuccess: () => client.resetQueries(),
  })
  const change = useMutation({
    mutationFn: () =>
      api.post('/auth/password', { current_password: me.has_password ? current : null, new_password: next }),
    onSuccess: () => {
      setDone(true)
      setOpen(false)
      setCurrent('')
      setNext('')
      void client.invalidateQueries({ queryKey: ['me'] })
    },
  })

  function submit(event: FormEvent) {
    event.preventDefault()
    change.mutate()
  }

  return (
    <section className="card">
      <h2>Your account</h2>
      <p>
        {me.name && <strong>{me.name} · </strong>}
        {me.email}
      </p>
      <p className="muted small">
        Signs in with {[me.has_password && 'password', me.has_google && 'Google'].filter(Boolean).join(' and ') || '—'}
      </p>
      {done && <p className="status good">✓ Password saved. Other devices were signed out.</p>}
      {open ? (
        <form className="form inline-form" onSubmit={submit}>
          {me.has_password && (
            <label className="field">
              <span>Current password</span>
              <input type="password" autoComplete="current-password" required value={current} onChange={(e) => setCurrent(e.target.value)} />
            </label>
          )}
          <label className="field">
            <span>New password (at least 10 characters)</span>
            <input type="password" autoComplete="new-password" required minLength={10} value={next} onChange={(e) => setNext(e.target.value)} />
          </label>
          {change.isError && <p className="error">{change.error.message}</p>}
          <div className="field-row">
            <button type="button" className="secondary" onClick={() => setOpen(false)}>
              Cancel
            </button>
            <button type="submit" disabled={change.isPending || next.length < 10}>
              Save password
            </button>
          </div>
        </form>
      ) : (
        <div className="settings-row">
          <button className="secondary" onClick={() => setOpen(true)}>
            {me.has_password ? 'Change password' : 'Set a password'}
          </button>
          <button className="secondary" onClick={() => logout.mutate()}>
            Sign out
          </button>
        </div>
      )}
    </section>
  )
}

export default function Settings({ me }: { me: Me }) {
  return (
    <>
      <AccountSection me={me} />
      <Reminders />
      <VoiceSettings />
      <Accounts />
      <Categories />
      <section className="card">
        <h2>Data</h2>
        <p className="muted small">Download every transaction as a spreadsheet-friendly CSV.</p>
        <a className="button secondary" href="/api/export/transactions.csv" download>
          Export CSV
        </a>
      </section>
      {me.is_admin && <AdminPanel />}
    </>
  )
}
