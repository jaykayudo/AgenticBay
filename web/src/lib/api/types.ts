import type { components } from "./schema";

/** Response and request shapes, named (from the generated schema). */
type S = components["schemas"];

export type Me = S["MeRead"];
export type ProfileUpdate = S["ProfileUpdate"];
export type AuthProviders = S["AuthProvidersRead"];
export type Limits = S["LimitsRead"];
export type LimitsUpdate = S["LimitsUpdate"];
export type Device = S["AuthSessionRead"];
export type ApiKey = S["ApiKeyRead"];
export type ApiKeyCreated = S["ApiKeyCreatedResponse"];
export type ApiKeyCreate = S["ApiKeyCreateRequest"];
export type ApiKeyLimits = S["ApiKeyLimitsRead"];
export type Notification = S["NotificationRead"];
export type NotificationList = S["NotificationListResponse"];
export type Preferences = S["PreferencesRead"];
export type ChainInfo = S["ChainRead"];
export type Meta = S["MetaRead"];
export type NotificationType = S["NotificationType"];
export type AgentCard = S["MarketplaceAgentCard"];
export type AgentDetail = S["MarketplaceAgentDetail"];
export type AgentAction = S["MarketplaceActionRead"];
export type AgentReview = S["MarketplaceReviewRead"];
export type SearchHit = S["MarketplaceSearchHit"];
export type Category = S["MarketplaceCategoryRead"];
export type PriceRange = S["PriceRange"];
