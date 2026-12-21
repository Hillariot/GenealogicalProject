// Generated from the existing FastAPI OpenAPI; see scripts/export_openapi.py.
import type { components } from './schema';

type Schemas = components['schemas'];
export type User = Schemas['UserRead'];
export type Role = User['role'];
export type TokenRead = Schemas['TokenRead'];
export type SessionRead = Schemas['SessionRead'];
export type Summary = Schemas['DocumentSummary'];
export type Kind = Summary['kind'];
export type Archive = Schemas['ArchiveRead'];
export type Page = Schemas['PageRead'];
export type GedcomPreview = Schemas['GedcomPreview'];
export type TabularPreview = Schemas['TabularPreview'];
export type TabularReview = Schemas['TabularReview'];
export type TablePreview = Schemas['TablePreview'];
export type Document = Schemas['DocumentRead'];
export type DocumentDeletion = Schemas['DocumentDeletionRead'];
export type DocumentList = Schemas['DocumentList'];
export type Job = Schemas['JobRead'];
export type JobStatus = Job['status'];
export type Artifact = Schemas['ArtifactRead'];
export type ResultList = Schemas['ResultList'];
export type CorrectionRequest = Schemas['CorrectionRequest'];
export type StructuredResult = Schemas['StructuredResult'];
export type StructuredPage = Schemas['StructuredPage'];
export type ReviewValue = Schemas['ReviewValue'];
export type StructuredCorrection = Schemas['StructuredCorrectionRead'];
export type StructuredCorrectionRequest = Schemas['StructuredCorrectionRequest'];
export type StructuredCorrectionList = Schemas['StructuredCorrectionList'];

export type Relation = Schemas['RelationRead'];
export type RelationList = Schemas['RelationList'];
export type RelationHistory = Schemas['RelationHistory'];
export type RelationDecision = Schemas['RelationDecisionRequest'];
export type ManualRelation = Schemas['ManualRelationRequest'];
export type RelationSpec = Schemas['RelationshipSpec'];
// Existing C-01 endpoint returns an untyped card; keep occurrence identity explicit.
export type MentionCard = {
  record_id?: string;
  person_id?: string | null;
  mention_id: string;
  document_id: string;
  page_id: string;
  current: boolean;
  text_version_id: string;
  extraction_version_id: string;
  record: {
    record: {
      mention: { name: ReviewValue; original_text: string; source_refs: Record<string, unknown>[] };
      facts: Record<string, unknown>[];
    };
  };
};
export type MentionList = { items: MentionCard[]; total: number; limit: number; offset: number };

export type GraphRelation = Pick<
  Relation,
  | 'id'
  | 'source_endpoint'
  | 'target_endpoint'
  | 'type'
  | 'direction'
  | 'status'
  | 'decision_version'
  | 'revision_id'
  | 'reviewed_evidence_current'
  | 'confidence_percent'
  | 'freshness'
  | 'source_refs'
  | 'evidence'
  | 'result'
>;
export type GraphList = Omit<RelationList, 'items'> & { items: GraphRelation[] };
