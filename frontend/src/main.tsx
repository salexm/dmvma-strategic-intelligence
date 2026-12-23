import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { App } from './App'
import './index.css'
import { DemoSession } from './session/demo'

// Loaded only when needed, so the public demo does not ship the internal sign-in code.
const source =
  import.meta.env.MODE === 'internal'
    ? new (await import('./session/internal')).InternalSession()
    : new DemoSession()

const root = document.getElementById('root')
if (root) {
  createRoot(root).render(
    <StrictMode>
      <App source={source} />
    </StrictMode>,
  )
}
