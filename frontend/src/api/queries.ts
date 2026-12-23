import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { useSession } from '../session/context'
import type { Params, Schemas } from './client'

function useApi<T>(path: string, params?: Params, enabled = true) {
  const { api } = useSession()
  return useQuery({
    queryKey: [path, params ?? {}],
    queryFn: ({ signal }) => api.get<T>(path, params, signal),
    enabled,
    placeholderData: params ? keepPreviousData : undefined,
  })
}

export const useOverview = () => useApi<Schemas['Overview']>('/overview')
export const useBenchmark = () => useApi<Schemas['Benchmark']>('/benchmark')
export const useMethodology = () => useApi<Schemas['Methodology']>('/methodology')
export const useOrganizations = (params: Params) =>
  useApi<Schemas['Page_OrganizationSummary_']>('/organizations', params)
export const useOrganization = (id: string) =>
  useApi<Schemas['OrganizationProfile']>(`/organizations/${encodeURIComponent(id)}`)
export const useFindings = (params: Params, enabled = true) =>
  useApi<Schemas['Page_PublishedFinding_']>('/findings', params, enabled)
export const useRecommendations = (params: Params) =>
  useApi<Schemas['RecommendationSummary'][]>('/recommendations', params)
export const useRecommendation = (id: string) =>
  useApi<Schemas['RecommendationDetail']>(`/recommendations/${encodeURIComponent(id)}`)
export const useRoadmap = (scope: 'published' | 'draft', enabled = true) =>
  useApi<Schemas['Roadmap']>('/roadmap', { scope }, enabled)
export const useReviewQueue = (params: Params) =>
  useApi<Schemas['Page_ReviewQueueItem_']>('/review/findings', params)
export const useReviewFinding = (id: string) =>
  useApi<Schemas['ReviewFinding']>(`/review/findings/${encodeURIComponent(id)}`)
export const useRuns = (params: Params) =>
  useApi<Schemas['Page_ResearchRun_']>('/research/runs', params)
export const useUsage = () => useApi<Schemas['Usage']>('/research/usage')
export const useFreshness = () => useApi<Schemas['Freshness']>('/research/freshness')
