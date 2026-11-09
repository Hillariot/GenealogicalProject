// Generated from the existing FastAPI OpenAPI; see scripts/export_openapi.py.
import type { components } from './schema';

type Schemas = components['schemas'];
export type User = Schemas['UserRead'];
export type Role = User['role'];
export type TokenRead = Schemas['TokenRead'];
export type Summary = Schemas['DocumentSummary'];
export type Kind = Summary['kind'];
export type Archive = Schemas['ArchiveRead'];
export type Page = Schemas['PageRead'];
export type Document = Schemas['DocumentRead'];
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
