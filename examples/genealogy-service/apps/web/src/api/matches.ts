// Shapes of the existing untyped C-01 routes; no Person/merge API is assumed.
import type { MentionCard } from './types';
export type MatchStatus = 'proposed' | 'confirmed' | 'rejected';
export type MatchItem = {
  id: string;
  status: MatchStatus;
  revision_id: string;
  current: boolean;
  comparison: Record<string, unknown>;
  candidate: MentionCard;
};
export type MatchList = { items: MatchItem[]; total: number; limit: number; offset: number };
export type MatchDetail = Omit<MatchItem, 'candidate'> & {
  left: MentionCard;
  right: MentionCard;
  merge_performed: false;
};
export type MatchDecision = {
  action: 'confirm' | 'reject';
  revision_id: string;
  reason: string | null;
};
