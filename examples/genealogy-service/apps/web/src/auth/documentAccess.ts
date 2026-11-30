import type { Document, User } from '../api/types';

export function canEditDocument(
  user: User | null | undefined,
  document: Pick<Document, 'visibility' | 'owner_id'>,
) {
  return (
    user?.role === 'researcher' &&
    (document.visibility !== 'private' || document.owner_id === user.id)
  );
}
