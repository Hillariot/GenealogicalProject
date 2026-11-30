import { expect, it } from 'vitest';
import { canEditDocument } from '../src/auth/documentAccess';
import { researcher, viewer } from './fixtures';

it('preserves researcher mutations for shared documents and only the private owner', () => {
  expect(canEditDocument(researcher, { visibility: 'shared', owner_id: null })).toBe(true);
  expect(canEditDocument(viewer, { visibility: 'shared' })).toBe(false);
  expect(canEditDocument(researcher, { visibility: 'private', owner_id: researcher.id })).toBe(
    true,
  );
  expect(canEditDocument(researcher, { visibility: 'private', owner_id: 'another-user' })).toBe(
    false,
  );
  expect(canEditDocument(null, { visibility: 'private', owner_id: researcher.id })).toBe(false);
  expect(canEditDocument(viewer, { visibility: 'private', owner_id: viewer.id })).toBe(false);
});
