// Windows: a terminal opened in "c:\" instead of "C:\" makes Vitest load itself twice and find no
// tests. Start it from the folder's real name.
import { chdir } from 'node:process'
import { realpathSync } from 'node:fs'
import { pathToFileURL } from 'node:url'

chdir(realpathSync.native('.'))
await import(pathToFileURL(realpathSync.native('node_modules/vitest/vitest.mjs')).href)
