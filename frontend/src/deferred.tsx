import { lazy, Suspense, type ComponentType } from 'react'

// Keep the graph and other open files usable while a feature downloads.
export function deferred<P extends object>(label: string, load: () => Promise<ComponentType<P>>) {
  const Feature = lazy(async () => {
    try {
      const View = await load()
      return { default: ({ input }: { input: P }) => <View {...input} /> }
    } catch {
      // A running tab may outlive the server's hashed assets after an upgrade.
      return { default: ({ input }: { input: P }) => {
        const close = 'onClose' in input && typeof input.onClose === 'function' ? input.onClose : undefined
        return <p role="alert">Could not load {label}. Reload the page to retry.
          {close && <button onClick={() => close()}>Close</button>}
        </p>
      } }
    }
  })
  return function Deferred(props: P) {
    return <Suspense fallback={<p role="status" data-loading-feature={label}>Loading {label}…</p>}>
      <Feature input={props} />
    </Suspense>
  }
}

export const MarkdownView = deferred('Markdown', () => import('./MarkdownView').then(m => m.MarkdownView))
