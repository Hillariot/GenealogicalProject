import type { components } from './schema';

type Schemas = components['schemas'];
export type OpenListSearch = Schemas['BackendSearchResult'];
export type OpenListCard = Schemas['OpenListExtraction'];
export type OpenListCandidate = Schemas['ExternalPersonCandidate'];
export type OpenListDecision = Schemas['OpenListReviewRead'];
export type OpenListDecisions = Schemas['OpenListReviewList'];
export type OpenListDecisionRequest = Schemas['OpenListReviewRequest'];
export type OpenListImportPreview = Schemas['OpenListImportPreview'];
export type OpenListImportConfirm = Schemas['OpenListImportConfirm'];
export type OpenListImportRead = Schemas['OpenListImportRead'];
export type OpenListRecordKey = { page_id: number; revision_id: number };
export type OpenListQuery = {
  criteria: Pick<Schemas['SearchQuery'], 'text' | 'place' | 'limit'>;
  characteristics?: Pick<Schemas['PersonCharacteristic'], 'text'>[];
};
