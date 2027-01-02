import assert from 'node:assert/strict'
import test from 'node:test'

import {
  decodePairingPayload,
  isDashboardRelayIngressCandidate,
  payloadToRelayCandidates,
  probeCandidate,
  probeCandidatesByPriority,
} from '../src/pairingQr.js'

test('accepts an API-less Dashboard ingress candidate with a direct Relay fallback', () => {
  const payload = decodePairingPayload(JSON.stringify({
    hermes: 3,
    dashboard_url: 'https://hermes.example.test',
    relay: { url: 'ws://192.168.1.20:8767', code: 'ABC123' },
    endpoints: [
      {
        role: 'https',
        priority: 0,
        recommended: true,
        dashboard: { url: 'https://hermes.example.test' },
        relay: {
          url: 'wss://hermes.example.test/api/plugins/hermes-relay/transport',
          transport_hint: 'wss',
        },
      },
      {
        role: 'lan',
        priority: 1,
        relay: { url: 'ws://192.168.1.20:8767', transport_hint: 'ws' },
      },
    ],
  }))

  const candidates = payloadToRelayCandidates(payload)
  assert.equal(payload.host, '')
  assert.equal(payload.key, '')
  assert.equal(candidates.length, 2)
  assert.equal(candidates[0]?.api, undefined)
  assert.deepEqual(candidates[0]?.dashboard, { url: 'https://hermes.example.test' })
  assert.equal(candidates[1]?.relay.url, 'ws://192.168.1.20:8767')
})

test('API-less candidate probes Relay health without inventing an API server', async () => {
  const originalFetch = globalThis.fetch
  let probed = ''
  globalThis.fetch = (async (input: URL | RequestInfo) => {
    probed = String(input)
    return new Response('', { status: 200 })
  }) as typeof fetch
  try {
    const candidate = payloadToRelayCandidates(decodePairingPayload(JSON.stringify({
      hermes: 3,
      relay: { url: 'ws://192.168.1.20:8767', code: 'ABC123' },
      endpoints: [{
        role: 'lan',
        priority: 0,
        relay: { url: 'ws://192.168.1.20:8767', transport_hint: 'ws' },
      }],
    })))[0]!
    const result = await probeCandidate(candidate, AbortSignal.timeout(1_000))
    assert.equal(result.reachable, true)
    assert.equal(probed, 'http://192.168.1.20:8767/health')
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('Dashboard ingress health success selects the ingress candidate over the direct Relay fallback', async () => {
  const originalFetch = globalThis.fetch
  const probed: string[] = []
  globalThis.fetch = (async (input: URL | RequestInfo) => {
    probed.push(String(input))
    return new Response('', { status: 200 })
  }) as typeof fetch
  try {
    const candidates = payloadToRelayCandidates(decodePairingPayload(JSON.stringify({
      hermes: 3,
      relay: { url: 'ws://192.168.1.21:8767', code: 'ABC123' },
      endpoints: [
        {
          role: 'https',
          priority: 0,
          recommended: true,
          dashboard: { url: 'https://dashboard-selection.example.test/base' },
          relay: {
            url: 'wss://dashboard-selection.example.test/base/api/plugins/hermes-relay/transport',
            transport_hint: 'wss',
          },
        },
        {
          role: 'lan',
          priority: 1,
          relay: { url: 'ws://192.168.1.21:8767', transport_hint: 'ws' },
        },
      ],
    })))

    const ingressProbe = 'https://dashboard-selection.example.test/base/api/plugins/hermes-relay/transport/health'
    assert.equal(isDashboardRelayIngressCandidate(candidates[0]!), true)
    const ingressHealth = await probeCandidate(candidates[0]!, AbortSignal.timeout(1_000))
    assert.equal(ingressHealth.reachable, true)
    assert.equal(probed[0], ingressProbe)
    const winner = await probeCandidatesByPriority(candidates)
    assert.equal(winner.relay.url, 'wss://dashboard-selection.example.test/base/api/plugins/hermes-relay/transport')
    assert.equal(isDashboardRelayIngressCandidate(winner), true)
    // The priority-0 ingress answers its /transport/health probe, so the
    // resolver never falls through to the plain LAN candidate.
    assert.ok(probed.every(url => url === ingressProbe))
    assert.ok(!probed.includes('http://192.168.1.21:8767/health'))
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('legacy top-level API and direct Relay payload remains selectable', async () => {
  const originalFetch = globalThis.fetch
  const probed: string[] = []
  globalThis.fetch = (async (input: URL | RequestInfo) => {
    probed.push(String(input))
    return new Response('', { status: 200 })
  }) as typeof fetch
  try {
    const candidate = payloadToRelayCandidates(decodePairingPayload(JSON.stringify({
      hermes: 2,
      host: '192.168.1.22',
      port: 8642,
      key: 'api-key',
      tls: false,
      relay: { url: 'ws://192.168.1.22:8767', code: 'ABC123' },
    })))[0]!

    assert.deepEqual(candidate.api, { host: '192.168.1.22', port: 8642, tls: false })
    assert.equal(candidate.relay.url, 'ws://192.168.1.22:8767')
    assert.equal(await probeCandidatesByPriority([candidate]), candidate)
    assert.deepEqual(probed, ['http://192.168.1.22:8642/health'])
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('a Dashboard-only invite probes the ingress health route and is accepted', async () => {
  const candidates = payloadToRelayCandidates(decodePairingPayload(JSON.stringify({
    hermes: 3,
    relay: { url: 'wss://dashboard-only.example.test/api/plugins/hermes-relay/transport', code: 'ABC123' },
    endpoints: [{ role: 'public', priority: 0,
      dashboard: { url: 'https://dashboard-only.example.test' },
      relay: { url: 'wss://dashboard-only.example.test/api/plugins/hermes-relay/transport' } }],
  })))
  const originalFetch = globalThis.fetch
  const probed: string[] = []
  globalThis.fetch = (async (input: URL | RequestInfo) => {
    probed.push(String(input))
    return new Response('', { status: 200 })
  }) as typeof fetch
  try {
    assert.equal(isDashboardRelayIngressCandidate(candidates[0]!), true)
    const winner = await probeCandidatesByPriority(candidates)
    assert.equal(winner.relay.url, 'wss://dashboard-only.example.test/api/plugins/hermes-relay/transport')
    assert.deepEqual(probed, [
      'https://dashboard-only.example.test/api/plugins/hermes-relay/transport/health',
    ])
  } finally {
    globalThis.fetch = originalFetch
  }
})
