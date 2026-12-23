import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { App } from '../App'
import { DemoSession } from '../session/demo'
import { finding, META, METHOD, page, problem, serve, type Call } from '../test/server'

const HASH = 'a'.repeat(64)
const DECIDE = 'POST /review/findings/12/decision'

function start(answers: Parameters<typeof serve>[0]) {
  const calls = serve({
    'GET /review/findings': page([finding(), finding({ id: 13, claim: 'Next one.' })]),
    'GET /review/findings/12': finding(),
    'GET /methodology': METHOD,
    ...answers,
  })
  sessionStorage.setItem('demo-role', 'reviewer')
  window.history.replaceState(null, '', '/review/12?status=pending')
  render(<App source={new DemoSession()} />)
  return calls
}
const sent = (calls: Call[]) => calls.filter((c) => c.method === 'POST' && c.path.includes('decision'))
const saved = (affected: object[] = []) => ({
  finding: finding({ review_status: 'approved' }),
  affected_recommendations: affected,
})

describe('deciding on a finding', () => {
  it('nothing is chosen in advance', async () => {
    const calls = start({})
    expect(await screen.findByRole('button', { name: 'Choose a decision' })).toBeDisabled()
    expect(screen.getByLabelText('Approve')).not.toBeChecked()
    expect(screen.getByLabelText('Reject')).not.toBeChecked()
    expect(sent(calls)).toEqual([])
  })

  it('an approval carries the version the reviewer saw and the chosen limits', async () => {
    const calls = start({ [DECIDE]: saved() })
    await userEvent.click(await screen.findByLabelText('Approve'))
    await userEvent.click(await screen.findByLabelText('Repeats another finding.'))
    await userEvent.click(screen.getByRole('button', { name: 'Save approval' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Add the finding numbers')
    expect(sent(calls)).toEqual([])
    await userEvent.type(screen.getByLabelText(/Numbers of the other findings/), '15, 16')
    await userEvent.click(screen.getByRole('button', { name: 'Save approval' }))
    expect(await screen.findByText('Decision saved')).toBeInTheDocument()
    expect(sent(calls)[0]?.body).toEqual({
      decision: 'approve',
      content_hash: HASH,
      expected_status: 'pending',
      comment: null,
      qualifications: [{ tag: 'Q-SAME', refs: [15, 16] }],
    })
  })

  it('a rejection needs a reason, and says what it affects', async () => {
    const calls = start({
      [DECIDE]: saved([
        { recommendation_id: 4, title: 'Lend lanterns', review_status: 'approved' },
        { recommendation_id: 5, title: 'A draft', review_status: 'pending' },
      ]),
    })
    await userEvent.click(await screen.findByLabelText('Reject'))
    const reason = screen.getByLabelText('Reason')
    expect(reason).toBeRequired()
    await userEvent.selectOptions(reason, 'Outdated')
    await userEvent.click(screen.getByRole('button', { name: 'Save rejection' }))
    expect(await screen.findByText(/viewers cannot see/)).toHaveTextContent('Lend lanterns')
    expect(screen.queryByText('A draft')).toBeNull()
    expect(sent(calls)[0]?.body).toMatchObject({ decision: 'reject', reason: 'outdated' })
    expect(screen.getByRole('button', { name: 'Next finding' })).toBeInTheDocument()
  })

  it('someone else was faster: nothing is lost and the current version can be loaded', async () => {
    const calls = start({ [DECIDE]: problem(409, 'conflict', 'It was changed meanwhile') })
    await userEvent.click(await screen.findByLabelText('Approve'))
    await userEvent.click(screen.getByRole('button', { name: 'Save approval' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('It was changed meanwhile')
    const before = calls.filter((c) => c.path === '/review/findings/12').length
    await userEvent.click(screen.getByRole('button', { name: 'Show the current version' }))
    await waitFor(() =>
      expect(calls.filter((c) => c.path === '/review/findings/12').length).toBeGreaterThan(before),
    )
  })

  it('a blocked approval says why', async () => {
    start({ 'GET /review/findings/12': finding({ approval_blocker: 'the text is not in the page' }) })
    expect(await screen.findByText(/the text is not in the page/)).toBeInTheDocument()
    expect(screen.getByLabelText('Approve')).toBeDisabled()
    expect(screen.getByLabelText('Reject')).toBeEnabled()
  })
})

describe('the public demo', () => {
  it('has no buttons to decide when reviews are off', async () => {
    start({ 'GET /meta': { ...META, reviews_enabled: false } })
    expect(await screen.findByText('This demo is read-only')).toBeInTheDocument()
    expect(screen.queryByLabelText('Approve')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Reset demo' })).toBeNull()
  })

  it('never offers free text that other visitors would read', async () => {
    start({})
    await userEvent.click(await screen.findByLabelText('Approve'))
    expect(screen.queryByLabelText(/Comment/)).toBeNull()
    await userEvent.click(screen.getByLabelText('Reject'))
    expect(screen.queryByLabelText(/Comment/)).toBeNull()
  })
})
