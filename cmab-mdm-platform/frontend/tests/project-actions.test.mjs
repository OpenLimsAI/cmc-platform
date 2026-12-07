import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createRequire } from 'node:module';
import { mkdirSync } from 'node:fs';

const require = createRequire(import.meta.url);
const { buildSync } = require(createRequire(require.resolve('vite')).resolve('esbuild'));

mkdirSync('/tmp/mdm-project-action-tests', { recursive: true });
buildSync({
  entryPoints: ['./src/modules/projects/constants.ts'],
  absWorkingDir: process.cwd(),
  outfile: '/tmp/mdm-project-action-tests/constants.cjs',
  bundle: true,
  platform: 'node',
  format: 'cjs',
  logLevel: 'silent',
});
const { AVAILABLE_PROJECT_ACTIONS } = require('/tmp/mdm-project-action-tests/constants.cjs');

test('pre-start projects only expose cancel and never terminate', () => {
  assert.deepEqual(AVAILABLE_PROJECT_ACTIONS.proposed, ['approve', 'cancel']);
  assert.deepEqual(AVAILABLE_PROJECT_ACTIONS.initiated, ['start', 'cancel']);
});

test('started projects only expose terminate and never cancel', () => {
  assert.deepEqual(AVAILABLE_PROJECT_ACTIONS.active, ['hold', 'complete', 'terminate']);
  assert.deepEqual(AVAILABLE_PROJECT_ACTIONS.on_hold, ['resume', 'terminate']);
});

test('terminal project states expose no further lifecycle actions', () => {
  assert.deepEqual(AVAILABLE_PROJECT_ACTIONS.completed, []);
  assert.deepEqual(AVAILABLE_PROJECT_ACTIONS.terminated, []);
  assert.deepEqual(AVAILABLE_PROJECT_ACTIONS.cancelled, []);
});
