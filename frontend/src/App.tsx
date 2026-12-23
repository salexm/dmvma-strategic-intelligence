import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Component, type ReactNode } from 'react'
import { BrowserRouter, Link, Route, Routes } from 'react-router'
import { ApiError } from './api/client'
import { Layout } from './components/Layout'
import { Button, Notice, PageHeader } from './components/ui'
import { BenchmarkingPage } from './pages/Benchmarking'
import { OperationsPage } from './pages/Operations'
import { OrganizationPage } from './pages/Organization'
import { OrganizationsPage } from './pages/Organizations'
import { OverviewPage } from './pages/Overview'
import { RecommendationPage } from './pages/Recommendation'
import { RecommendationsPage } from './pages/Recommendations'
import { ReviewPage } from './pages/Review'
import { useSession, type Role } from './session/context'
import { SessionProvider } from './session/SessionProvider'
import type { DemoSession } from './session/demo'
import type { InternalSession } from './session/internal'

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        // Only problems that can pass by themselves are worth another try.
        retry: (count, error) =>
          count < 2 && error instanceof ApiError && (error.status === 0 || error.status >= 500),
      },
    },
  })
}

function For({ role, title, children }: { role: Role; title: string; children: ReactNode }) {
  const { can } = useSession()
  if (can(role)) return children
  return (
    <>
      <PageHeader title={title} />
      <Notice title="This page is for reviewers">
        Your account can read published results, but not work in progress.
      </Notice>
    </>
  )
}

function NotFound() {
  return (
    <>
      <PageHeader title="Page not found" intro="The address may be old or mistyped." />
      <Link to="/" className="text-accent underline underline-offset-2">
        Go to the overview
      </Link>
    </>
  )
}

/** Last resort: a display mistake must not leave an empty screen. */
class Boundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  override state = { failed: false }
  static getDerivedStateFromError() {
    return { failed: true }
  }
  override render() {
    if (!this.state.failed) return this.props.children
    return (
      <main className="mx-auto max-w-lg p-10 text-center" role="alert">
        <h1 className="text-xl font-semibold">Something went wrong on this page</h1>
        <p className="text-muted my-3">Your data is not affected.</p>
        <Button onClick={() => window.location.assign('/')}>Start again</Button>
      </main>
    )
  }
}

export function Pages() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<OverviewPage />} />
        <Route path="organizations" element={<OrganizationsPage />} />
        <Route path="organizations/:id" element={<OrganizationPage />} />
        <Route path="benchmarking" element={<BenchmarkingPage />} />
        <Route path="recommendations" element={<RecommendationsPage />} />
        <Route path="recommendations/:id" element={<RecommendationPage />} />
        <Route
          path="review/:id?"
          element={
            <For role="reviewer" title="Evidence review">
              <ReviewPage />
            </For>
          }
        />
        <Route
          path="operations"
          element={
            <For role="reviewer" title="Research operations">
              <OperationsPage />
            </For>
          }
        />
        <Route path="*" element={<NotFound />} />
      </Route>
    </Routes>
  )
}

export function App({ source }: { source: DemoSession | InternalSession }) {
  return (
    <Boundary>
      <QueryClientProvider client={createQueryClient()}>
        <SessionProvider source={source}>
          <BrowserRouter>
            <Pages />
          </BrowserRouter>
        </SessionProvider>
      </QueryClientProvider>
    </Boundary>
  )
}
