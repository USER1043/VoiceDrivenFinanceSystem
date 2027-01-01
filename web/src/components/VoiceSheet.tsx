import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type FormEvent, useEffect, useRef, useState } from 'react'
import {
  type AnswerItem,
  api,
  type BudgetDraft,
  type Cadence,
  type CommandOut,
  type ConfirmOut,
  type EntryDraft,
  type Kind,
  type PendingAction,
  type ReminderDraft,
  type VoiceStatus,
} from '../api'
import { fromLocalInput, toLocalInput } from '../dates'
import { formatINR, paiseToInput, parseRupees } from '../money'
import { shrinkPhoto } from '../photo'
import { groupedCategories, useAccounts, useCategories } from '../queries'
import {
  browserRecognitionAvailable,
  type Listening,
  listenInBrowser,
  type Recording,
  recordingAvailable,
  speak,
  startRecording,
} from '../voice'
import { AlertList } from './AlertToast'
import BudgetMeter from './BudgetMeter'
import Modal from './Modal'

type Phase = 'idle' | 'listening' | 'thinking' | 'answered' | 'saved'

const EXAMPLES = [
  'paid 180 for auto',
  'swiggy 450 yesterday',
  'how much did I spend on food this month?',
  'remind me to pay rent 15000 on the 5th every month',
  'actually it was 200 · undo that',
]

/** The spoken answer, with the numbers behind it: bars, or budget meters. */
function AnswerCard({ message, items }: { message: string; items: AnswerItem[] }) {
  const max = Math.max(...items.map((i) => i.amount_paise), 1)
  return (
    <div className="answer">
      <p className="proposal-message">{message}</p>
      {items.length > 0 && (
        <ul className="cat-bars">
          {items.map((i) =>
            i.limit_paise ? (
              <li key={i.label}>
                <BudgetMeter name={i.label} spent={i.amount_paise} amount={i.limit_paise} />
              </li>
            ) : (
              <li key={i.label} className="cat-link">
                <span className="cat-row">
                  <span>{i.label}</span>
                  <span>{formatINR(i.amount_paise, { whole: true })}</span>
                </span>
                <span className="track">
                  <span className="fill" style={{ width: `${Math.max((i.amount_paise / max) * 100, 1)}%` }} />
                </span>
              </li>
            ),
          )}
        </ul>
      )}
    </div>
  )
}

const CADENCES: { value: Cadence; label: string }[] = [
  { value: 'monthly', label: 'Every month' },
  { value: 'weekly', label: 'Every week' },
  { value: 'yearly', label: 'Every year' },
]

function CategorySelect({
  value,
  onChange,
  kind,
  required,
  emptyLabel,
}: {
  value: string
  onChange: (v: string) => void
  kind: Kind
  required?: boolean
  emptyLabel?: string
}) {
  const categories = useCategories()
  const groups = groupedCategories(categories.data ?? [], kind)
  return (
    <label className="field">
      <span>Category</span>
      <select value={value} onChange={(e) => onChange(e.target.value)} required={required}>
        {emptyLabel && <option value="">{emptyLabel}</option>}
        {groups.map(({ parent, children }) => [
          <option key={parent.id} value={parent.id}>
            {parent.name}
          </option>,
          ...children.map((c) => (
            <option key={c.id} value={c.id}>
              {'  '}
              {c.name}
            </option>
          )),
        ])}
      </select>
    </label>
  )
}

/** The confirm card: every field the parser filled can be corrected before saving. */
function ProposalCard({
  action,
  message,
  onDone,
  onCancel,
}: {
  action: PendingAction
  message: string
  onDone: (out: ConfirmOut) => void
  onCancel: () => void
}) {
  const accounts = useAccounts()
  const d = action.data as Partial<EntryDraft & ReminderDraft & BudgetDraft>
  const tool = action.tool
  const isTxn = tool === 'add_transaction' || tool === 'edit_transaction'
  const isReminder = tool === 'create_reminder'
  const [amount, setAmount] = useState(d.amount_paise ? paiseToInput(d.amount_paise) : '')
  const [categoryId, setCategoryId] = useState(d.category_id?.toString() ?? '')
  const [accountId, setAccountId] = useState(d.account_id?.toString() ?? '')
  const [when, setWhen] = useState(() => (isTxn && d.occurred_at ? toLocalInput(d.occurred_at) : ''))
  const [name, setName] = useState(d.name ?? '')
  const [due, setDue] = useState(d.next_due_on ?? '')
  const [cadence, setCadence] = useState<Cadence>(d.cadence ?? 'monthly')
  const paise = parseRupees(amount)
  // A bill may have no amount (it varies); everything else needs one.
  const amountOk = tool === 'delete_transaction' || paise !== null || (isReminder && amount.trim() === '')

  const confirm = useMutation({
    mutationFn: () => {
      const overrides: Record<string, unknown> = {}
      if (tool !== 'delete_transaction') {
        if (paise !== null && paise !== d.amount_paise) overrides.amount_paise = paise
        const category = categoryId ? Number(categoryId) : null
        if (category !== (d.category_id ?? null)) overrides.category_id = category
      }
      if (isTxn) {
        if (Number(accountId) !== d.account_id) overrides.account_id = Number(accountId)
        if (d.occurred_at && when !== toLocalInput(d.occurred_at)) overrides.occurred_at = fromLocalInput(when)
      }
      if (isReminder) {
        if (name.trim() && name.trim() !== d.name) overrides.name = name.trim()
        if (due && due !== d.next_due_on) overrides.next_due_on = due
        if (cadence !== d.cadence) overrides.cadence = cadence
      }
      return api.post<ConfirmOut>(`/pending-actions/${action.id}/confirm`, overrides)
    },
    onSuccess: onDone,
  })
  const cancel = useMutation({
    mutationFn: () => api.post(`/pending-actions/${action.id}/cancel`),
    onSettled: onCancel,
  })

  function submit(event: FormEvent) {
    event.preventDefault()
    confirm.mutate()
  }

  const kind: Kind = isTxn && d.kind === 'income' ? 'income' : 'expense'
  const amountLabel = isReminder
    ? 'Amount (₹, optional)'
    : tool === 'set_budget'
      ? 'Monthly budget (₹)'
      : kind === 'income'
        ? 'Received (₹)'
        : 'Amount (₹)'

  return (
    <form className="form proposal" onSubmit={submit}>
      <p className="proposal-message">{message}</p>
      {isReminder && (
        <label className="field">
          <span>Bill</span>
          <input value={name} onChange={(e) => setName(e.target.value)} maxLength={80} required />
        </label>
      )}
      {tool !== 'delete_transaction' && (
        <div className="field-row">
          <label className="field">
            <span>{amountLabel}</span>
            <input
              inputMode="decimal"
              value={amount}
              placeholder={isReminder ? 'Varies' : undefined}
              aria-invalid={!amountOk}
              onChange={(e) => setAmount(e.target.value)}
            />
          </label>
          <CategorySelect
            value={categoryId}
            onChange={setCategoryId}
            kind={kind}
            required={tool === 'set_budget'}
            emptyLabel={tool === 'set_budget' ? undefined : isReminder ? 'None' : 'Uncategorised'}
          />
        </div>
      )}
      {isTxn && (
        <>
          <label className="field">
            <span>Account</span>
            <select value={accountId} onChange={(e) => setAccountId(e.target.value)}>
              {accounts.data
                ?.filter((a) => !a.archived || a.id === d.account_id)
                .map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name}
                  </option>
                ))}
            </select>
          </label>
          <label className="field">
            <span>When</span>
            <input type="datetime-local" value={when} onChange={(e) => setWhen(e.target.value)} />
          </label>
        </>
      )}
      {isReminder && (
        <div className="field-row">
          <label className="field">
            <span>Next due</span>
            <input type="date" value={due} onChange={(e) => setDue(e.target.value)} required />
          </label>
          <label className="field">
            <span>Repeats</span>
            <select value={cadence} onChange={(e) => setCadence(e.target.value as Cadence)}>
              {CADENCES.map((c) => (
                <option key={c.value} value={c.value}>
                  {c.label}
                </option>
              ))}
            </select>
          </label>
        </div>
      )}
      {isTxn && (d.merchant || d.note) && (
        <p className="muted small">
          {[d.merchant && `At ${d.merchant}`, d.note].filter(Boolean).join(' · ')}
        </p>
      )}
      {confirm.isError && <p className="error">{confirm.error.message}</p>}
      <div className="field-row">
        <button type="button" className="secondary" onClick={() => cancel.mutate()} disabled={cancel.isPending}>
          Cancel
        </button>
        <button
          type="submit"
          className={tool === 'delete_transaction' ? 'danger' : undefined}
          disabled={!amountOk || confirm.isPending}
        >
          {confirm.isPending ? 'Saving…' : tool === 'delete_transaction' ? 'Delete' : 'Confirm'}
        </button>
      </div>
    </form>
  )
}

export default function VoiceSheet({ onClose }: { onClose: () => void }) {
  const client = useQueryClient()
  const status = useQuery({ queryKey: ['voice-status'], queryFn: () => api.get<VoiceStatus>('/voice/status'), staleTime: 300_000 })
  const [phase, setPhase] = useState<Phase>('idle')
  const [interim, setInterim] = useState('')
  const [result, setResult] = useState<CommandOut | null>(null)
  const [saved, setSaved] = useState<ConfirmOut | null>(null)
  const [error, setError] = useState('')
  const [typed, setTyped] = useState('')
  const [reading, setReading] = useState(false)
  // When the app asked a follow-up, the next utterance is combined with the earlier one.
  const previous = useRef<string | null>(null)
  const recording = useRef<Recording | null>(null)
  const listening = useRef<Listening | null>(null)
  const photoInput = useRef<HTMLInputElement>(null)

  const serverStt = status.data?.server_stt ?? false
  const canSpeak = status.isSuccess && (serverStt ? recordingAvailable() : browserRecognitionAvailable())

  const closed = useRef(false)
  useEffect(() => {
    closed.current = false // StrictMode runs the clean-up once in development
    return () => {
      closed.current = true
      recording.current?.cancel()
      listening.current?.cancel()
    }
  }, [])

  function handle(out: CommandOut) {
    if (closed.current) return // the sheet was closed while waiting; don't start talking now
    setResult(out)
    setPhase('answered')
    if (out.status === 'clarify') {
      previous.current = [previous.current, out.transcript].filter(Boolean).join(' ')
    } else {
      previous.current = null
    }
    speak(out.message)
  }

  function fail(message: string) {
    setError(message)
    setPhase('idle')
  }

  async function sendText(text: string, via: 'voice' | 'text' = 'text') {
    if (!text.trim()) {
      fail("I didn't catch that. Try again or type it.")
      return
    }
    setPhase('thinking')
    try {
      handle(await api.post<CommandOut>('/commands', { text, previous: previous.current, via }))
    } catch (e) {
      fail((e as Error).message)
    }
  }

  async function sendAudio(blob: Blob, filename: string) {
    setPhase('thinking')
    const form = new FormData()
    form.append('audio', blob, filename)
    if (previous.current) form.append('previous', previous.current)
    try {
      handle(await api.upload<CommandOut>('/voice', form))
    } catch (e) {
      fail((e as Error).message)
    }
  }

  async function sendPhoto(file: File) {
    setError('')
    setInterim('')
    setResult(null)
    previous.current = null
    setReading(true)
    setPhase('thinking')
    try {
      const form = new FormData()
      form.append('photo', await shrinkPhoto(file), 'receipt.jpg')
      handle(await api.upload<CommandOut>('/receipts', form))
    } catch (e) {
      fail((e as Error).message)
    } finally {
      setReading(false)
    }
  }

  async function stopListening() {
    if (recording.current) {
      const current = recording.current
      recording.current = null
      const { blob, filename } = await current.stop()
      await sendAudio(blob, filename)
    } else {
      listening.current?.stop()
    }
  }

  async function startListening() {
    setError('')
    setInterim('')
    setResult(null)
    window.speechSynthesis?.cancel()
    try {
      if (serverStt) {
        recording.current = await startRecording(() => void stopListening())
      } else {
        listening.current = listenInBrowser({
          onInterim: setInterim,
          onFinal: (text) => {
            listening.current = null
            setInterim(text)
            void sendText(text, 'voice')
          },
          onError: (message) => {
            listening.current = null
            fail(message)
          },
        })
      }
      setPhase('listening')
    } catch (e) {
      const denied = e instanceof DOMException && e.name === 'NotAllowedError'
      fail(denied ? 'Microphone permission was denied. You can type instead.' : (e as Error).message)
    }
  }

  function submitTyped(event: FormEvent) {
    event.preventDefault()
    const text = typed
    setTyped('')
    setInterim(text)
    void sendText(text)
  }

  async function undo() {
    if (!saved?.transaction) return
    await api.delete(`/transactions/${saved.transaction.id}`)
    await client.invalidateQueries()
    setSaved(null)
    setPhase('idle')
    speak('Undone.')
  }

  function onSaved(out: ConfirmOut) {
    setSaved(out)
    setResult(null)
    setPhase('saved')
    speak(out.message)
    void client.invalidateQueries()
  }

  const showMic = phase !== 'thinking' && !(phase === 'answered' && result?.status === 'proposal')

  return (
    <Modal title="Say it" onClose={onClose}>
      <div className="voice">
        {phase === 'answered' && result?.status === 'proposal' && result.action ? (
          <ProposalCard
            action={result.action}
            message={result.message}
            onDone={onSaved}
            onCancel={() => {
              setResult(null)
              setPhase('idle')
            }}
          />
        ) : (
          <>
            {interim && <p className="transcript">“{interim}”</p>}
            {phase === 'thinking' && <p className="muted">{reading ? 'Reading the photo…' : 'Understanding…'}</p>}
            {phase === 'answered' && result?.status === 'answer' && (
              <AnswerCard message={result.message} items={result.answer?.items ?? []} />
            )}
            {phase === 'answered' && result && result.status !== 'answer' && (
              <p className={result.status === 'clarify' ? 'voice-question' : 'muted'}>{result.message}</p>
            )}
            {phase === 'saved' && saved && (
              <>
                <div className="saved">
                  {/* The spoken message also reads the alerts; they are listed below instead. */}
                  <p>
                    ✓{' '}
                    {saved.tool === 'add_transaction' && saved.transaction
                      ? `Saved ${formatINR(saved.transaction.amount_paise)}.`
                      : saved.message}
                  </p>
                  {saved.tool === 'add_transaction' && saved.transaction && (
                    <button type="button" className="secondary" onClick={() => void undo()}>
                      Undo
                    </button>
                  )}
                </div>
                {saved.alerts.length > 0 && <AlertList alerts={saved.alerts} />}
              </>
            )}
            {error && <p className="error">{error}</p>}

            {showMic && canSpeak && (
              <button
                type="button"
                className={phase === 'listening' ? 'mic mic-on' : 'mic'}
                aria-label={phase === 'listening' ? 'Stop and send' : 'Start speaking'}
                onClick={() => void (phase === 'listening' ? stopListening() : startListening())}
              >
                {phase === 'listening' ? '■' : '🎙'}
              </button>
            )}
            {showMic && canSpeak && (
              <p className="muted small center">
                {phase === 'listening'
                  ? serverStt
                    ? 'Listening… tap to send'
                    : 'Listening…'
                  : result?.status === 'clarify'
                    ? 'Tap and answer'
                    : 'Tap and say something like:'}
              </p>
            )}
            {phase === 'idle' && !result && (
              <ul className="examples">
                {EXAMPLES.map((e) => (
                  <li key={e}>“{e}”</li>
                ))}
              </ul>
            )}
            {status.isSuccess && !canSpeak && (
              <p className="muted small">Voice input isn't available in this browser; type instead.</p>
            )}

            {phase !== 'listening' && phase !== 'thinking' && (
              <form className="type-row" onSubmit={submitTyped}>
                <input
                  value={typed}
                  onChange={(e) => setTyped(e.target.value)}
                  placeholder={result?.status === 'clarify' ? 'Type the answer' : 'Or type it'}
                  aria-label="Type a command"
                  maxLength={500}
                />
                <button type="submit" disabled={!typed.trim()}>
                  Send
                </button>
              </form>
            )}
            {status.data?.receipts && phase !== 'listening' && phase !== 'thinking' && (
              <div className="scan">
                {/* No `capture`, so phones offer both the camera and saved screenshots. */}
                <input
                  ref={photoInput}
                  type="file"
                  accept="image/*"
                  hidden
                  onChange={(e) => {
                    const file = e.target.files?.[0]
                    e.target.value = '' // so the same photo can be picked again
                    if (file) void sendPhoto(file)
                  }}
                />
                <button type="button" className="secondary wide" onClick={() => photoInput.current?.click()}>
                  📷 Scan a receipt or payment screenshot
                </button>
                <p className="muted small">The photo is sent to an AI service to be read. VoxFin doesn’t keep it.</p>
              </div>
            )}
          </>
        )}
      </div>
    </Modal>
  )
}
