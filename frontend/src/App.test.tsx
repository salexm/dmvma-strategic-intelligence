import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { App } from './App'
import { DemoSession } from './session/demo'
import type { InternalSession } from './session/internal'
import { META, organization, page, problem, serve, type Call } from './test/server'

function start(path: string, role?: 'reviewer') {
  if (role) sessionStorage.setItem('demo-role', role)
  window.history.replaceState(null, '', path)
  return render(<App source={new DemoSession()} />)
}

describe('starting the app', () => {
  it('everyone in the demo starts as a viewer, whatever the browser has stored', async () => {
    sessionStorage.setItem('demo-role', 'admin')
    const calls = serve({ 'GET /organizations': page([]) })
    start('/organizations')
    await screen.findByText('No organization matches')
    expect(calls.find((c) => c.path === '/demo/session')?.body).toEqual({ role: 'viewer' })
    const role = screen.getByLabelText('Explore as')
    expect(within(role).getAllByRole('option').map((o) => o.textContent)).toEqual([
      'Viewer (read only)',
      'Reviewer',
    ])
  })

  it('refuses to load anything from an API of the other kind', async () => {
    const calls = serve({ 'GET /meta': { ...META, mode: 'internal' } })
    start('/')
    expect(await screen.findByRole('alert')).toHaveTextContent('Wrong server')
    expect(calls.map((c) => c.path)).toEqual(['/meta'])
  })

  it('explains an account without a role', async () => {
    serve({ 'GET /me': problem(403, 'no_access', 'No role') })
    start('/')
    expect(await screen.findByRole('alert')).toHaveTextContent('nobody has given this account a role')
  })

  it('asks for a sign-in before any data is requested', async () => {
    const calls = serve({})
    const session = {
      token: () => Promise.resolve(null),
      renew: () => Promise.resolve(false),
      signIn: () => Promise.resolve('The email address or password is not right.'),
      signOut: () => Promise.resolve(),
    } as unknown as InternalSession
    render(<App source={session} />)
    await userEvent.type(await screen.findByLabelText('Email'), 'a@example.org')
    await userEvent.type(screen.getByLabelText('Password'), 'wrong-password')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('not right')
    expect(calls.map((c) => c.path)).toEqual(['/meta'])
  })
})

describe('roles', () => {
  it.each(['/review', '/review/12', '/operations'])(
    'a viewer opening %s sees an explanation and nothing is requested',
    async (path) => {
      const calls = serve({})
      start(path)
      expect(await screen.findByText('This page is for reviewers')).toBeInTheDocument()
      expect(screen.queryByRole('link', { name: 'Evidence review' })).toBeNull()
      expect(calls.some((c) => /review|research/.test(c.path))).toBe(false)
    },
  )

  it('switching the role asks for a new token and drops what was loaded', async () => {
    const calls = serve({ 'GET /organizations': page([]) })
    start('/organizations')
    await userEvent.selectOptions(await screen.findByLabelText('Explore as'), 'reviewer')
    expect(await screen.findByRole('link', { name: 'Evidence review' })).toBeInTheDocument()
    await waitFor(() => {
      const list = calls.filter((c) => c.path === '/organizations')
      expect(list.map((c) => c.token)).toEqual(['token-viewer', 'token-reviewer'])
    })
  })

  it('a viewer cannot ask for drafts through the address', async () => {
    const calls = serve({ 'GET /recommendations': () => [] })
    start('/recommendations?show=all&status=pending')
    await screen.findByText('Nothing has been published yet')
    expect(calls.at(-1)?.query.toString()).toBe('published=true')
    expect(screen.queryByText('Including drafts')).toBeNull()
  })

  it('a reviewer can', async () => {
    const calls = serve({ 'GET /recommendations': () => [] })
    start('/recommendations?show=all&status=pending', 'reviewer')
    expect(await screen.findByText('You are looking at work in progress')).toBeInTheDocument()
    await screen.findByText('No recommendation matches')
    expect(calls.at(-1)?.query.toString()).toBe('review_status=pending')
  })
})

describe('organization list', () => {
  const list = (calls: Call[]) => calls.filter((c) => c.path === '/organizations')

  it('shows the states apart', async () => {
    serve({
      'GET /organizations': page([
        organization({ id: 1, name: 'A', research_status: 'not_researched', tier: 'core_peer', rank: 1 }),
        organization({ id: 2, name: 'B', research_status: 'awaiting_review', findings_collected: 2 }),
        organization({ id: 3, name: 'C', research_status: 'reviewed', tier: 'low_relevance', rank: 9 }),
      ]),
    })
    start('/organizations')
    const row = async (name: string) =>
      (await screen.findAllByRole('row')).find((r) => within(r).queryByRole('link', { name }))
    expect(await row('A')).toHaveTextContent(/Close peer#1Not researchedNo findingsNever/)
    expect(await row('B')).toHaveTextContent(/Not ratedNot enough evidence yet0 approved of 2/)
    expect(await row('C')).toHaveTextContent(/Low relevance#9Reviewed evidence/)
  })

  it('filters live in the address and go back to page 1', async () => {
    const calls = serve({ 'GET /organizations': page([organization()], 45) })
    start('/organizations?page=2')
    expect(await screen.findByText('Page 2 of 3')).toBeInTheDocument()
    await userEvent.selectOptions(screen.getByLabelText('Relevance'), 'Low relevance')
    await waitFor(() => expect(window.location.search).toBe('?relevance=low_relevance'))
    await waitFor(() => expect(list(calls).at(-1)?.query.get('tier')).toBe('low_relevance'))
    expect(list(calls).at(-1)?.query.get('page')).toBe('1')
    await userEvent.type(screen.getByLabelText('Search by name'), 'lantern')
    await waitFor(() => expect(list(calls).at(-1)?.query.get('q')).toBe('lantern'))
    await userEvent.click(screen.getByRole('button', { name: 'Clear filters' }))
    await waitFor(() => expect(window.location.search).toBe(''))
    expect(screen.getByLabelText('Search by name')).toHaveValue('')
  })

  it('ignores nonsense in the address', async () => {
    const calls = serve({ 'GET /organizations': page([]) })
    start('/organizations?relevance=best&research=<x>&page=-4&sort=evil')
    await screen.findByText('No organization matches')
    expect(list(calls)[0]?.query.toString()).toBe('sort=rank&page=1&page_size=20')
  })

  it('pages forward and stops at the end', async () => {
    const calls = serve({ 'GET /organizations': page([organization()], 21) })
    start('/organizations')
    expect(await screen.findByText('1–20 of 21 organizations')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Previous' })).toBeDisabled()
    await userEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByText('21–21 of 21 organizations')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled()
    expect(list(calls).at(-1)?.query.get('page')).toBe('2')
  })
})

describe('loading and failing', () => {
  it('says that it is loading', async () => {
    serve({ 'GET /organizations': () => new Promise<object>(() => {}) })
    start('/organizations')
    expect(await screen.findByRole('status', { name: 'Loading organizations…' })).toBeInTheDocument()
  })

  it('a failed page can be tried again', async () => {
    let broken = true
    serve({
      'GET /organizations': () =>
        broken ? problem(429, 'too_many_requests', 'Slow down') : page([]),
    })
    start('/organizations')
    expect(await screen.findByRole('alert')).toHaveTextContent('Too many requests')
    broken = false
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('No organization matches')).toBeInTheDocument()
  })

  it.each([
    ['/organizations/9', 'Organization'],
    ['/recommendations/9', 'Recommendation'],
  ])('%s that does not exist still has a heading', async (path, title) => {
    serve({ [`GET ${path}`]: problem(404, 'not_found', 'Not found') })
    start(path)
    expect(await screen.findByRole('alert')).toHaveTextContent('Not found')
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(title)
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
  })

  it('an unknown address has its own page', async () => {
    serve({})
    start('/nowhere')
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('Page not found')
  })
})
