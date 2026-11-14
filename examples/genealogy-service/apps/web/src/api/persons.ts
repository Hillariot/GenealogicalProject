import type { MentionCard } from './types';
import type { components } from './schema';

// Existing C-01 responses are untyped in OpenAPI; these describe their actual wire shape.
export type CataloguePerson = MentionCard & {
  catalogue: { surname: string | null; group: string | null; has_confirmed_relations: boolean };
};
export type PersonCatalogue = {
  items: CataloguePerson[];
  total: number;
  limit: number;
  offset: number;
};
export type MatchComparison = {
  score: number;
  explanations?: unknown[];
  contradictions?: unknown[];
  insufficient?: unknown[];
};
export type PersonMatch = {
  id: string;
  status: 'proposed' | 'confirmed' | 'rejected';
  current: boolean;
  revision_id: string;
  candidate: MentionCard;
  comparison: MatchComparison;
};
export type PersonMatchList = {
  items: PersonMatch[];
  total: number;
  limit: number;
  offset: number;
};
export type PersonSearchRequest = components['schemas']['MatchSearch'];
export type PersonSearchResult = {
  items: { candidate: MentionCard; comparison: MatchComparison; match_id: null }[];
  total: number;
  limit: number;
  offset: number;
  checked_candidates: number;
  truncated: boolean;
  query_is_archive_record: false;
};
