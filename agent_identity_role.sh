#!/usr/bin/env bash
# Gives hosted agents permission to say "I'm calling on behalf of user X".
#
# This is OPTION B (app-only): the workflow calls with its OWN agent identity. It does NOT pass
# the user's token (that's option A, delegated). See docs/10-agent-identity.html.
#
# Why: a hosted agent keeps its state per user. When a PERSON calls it, Foundry fills in the
# user ID from their Entra token. When another AGENT calls it (our workflow -> objectives-agent),
# the caller's agent identity has no user ID, and the hosting layer refuses:
#   "Foundry hosted requests require a trusted user ID and call ID."
# With the data action below, the calling agent may send `x-ms-user-identity`; without that
# header, the platform scopes the session to the caller's own identity (per the docs).
#
# What it does (idempotent: safe to run again):
#   1. Creates the custom role "Foundry Agent User Identity Impersonation" (if it doesn't exist).
#      The data action is NOT in any built-in role, so a custom role is the only way.
#   2. Assigns it to the agent identity (instance_identity.principal_id) of every agent given,
#      at the scope of the Foundry account (as in the docs' example).
#
# Source: https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/hosted-agent-permissions
#         (section "Delegate the end-user identity")
#
# Needs: az login, azd (env with FOUNDRY_PROJECT_ENDPOINT), jq, and rights to create roles and
#        role assignments (Owner or User Access Administrator).
# Run:   ./agent_identity_role.sh                      # both agents in azure.yaml
#        ./agent_identity_role.sh objectives-agent     # only the agents you name
# Role assignments can take up to ~10 minutes before they take effect.
set -euo pipefail

ROLE_NAME="Foundry Agent User Identity Impersonation"
DATA_ACTION="Microsoft.CognitiveServices/accounts/AIServices/agents/endpoints/UserIdentityImpersonation/action"
if (($#)); then AGENTS=("$@"); else AGENTS=(objectives-agent study-material-workflow); fi

# The account name is the first part of the endpoint host: https://<account>.services.ai.azure.com/...
ENDPOINT=$(azd env get-value FOUNDRY_PROJECT_ENDPOINT)
ACCOUNT=$(sed -E 's#https://([^.]+)\..*#\1#' <<<"$ENDPOINT")
SCOPE=$(az cognitiveservices account list --query "[?name=='$ACCOUNT'].id | [0]" -o tsv)
if [[ -z "$SCOPE" ]]; then
  echo "Foundry account '$ACCOUNT' not found in the current subscription (az account show)." >&2
  exit 1
fi
echo "Scope: $SCOPE"

# 1. The custom role. A role definition is tenant-wide by name, so check before creating.
if [[ -n $(az role definition list --custom-role-only true --name "$ROLE_NAME" --query "[0].id" -o tsv) ]]; then
  echo "Role '$ROLE_NAME' already exists."
else
  ROLE_FILE=$(mktemp --suffix .json)
  trap 'rm -f "$ROLE_FILE"' EXIT
  cat >"$ROLE_FILE" <<EOF
{
  "Name": "$ROLE_NAME",
  "IsCustom": true,
  "Description": "Lets a trusted caller (e.g. an agent identity) delegate the end-user identity to a hosted agent via the x-ms-user-identity header.",
  "Actions": [],
  "NotActions": [],
  "DataActions": ["$DATA_ACTION"],
  "NotDataActions": [],
  "AssignableScopes": ["$SCOPE"]
}
EOF
  az role definition create --role-definition "$ROLE_FILE" --output none
  echo "Created role '$ROLE_NAME'."
fi

# 2. Assign it to each agent's runtime identity. `azd ai agent show` returns
#    instance_identity.principal_id: the Entra agent identity the container runs as.
for agent in "${AGENTS[@]}"; do
  principal=$(azd ai agent show "$agent" -o json | jq -r '.instance_identity.principal_id // empty')
  if [[ -z "$principal" ]]; then
    echo "  $agent: no instance_identity.principal_id (is it deployed?), skipped." >&2
    continue
  fi
  # --assignee-object-id + principal type skips a Graph lookup (agent identities aren't users).
  # A brand-new role can take a moment to replicate; az retries the lookup by name itself.
  az role assignment create \
    --assignee-object-id "$principal" \
    --assignee-principal-type ServicePrincipal \
    --role "$ROLE_NAME" \
    --scope "$SCOPE" \
    --output none
  echo "  $agent ($principal): role assigned."
done

echo "Done. Wait up to ~10 minutes, then test with a fresh conversation:"
echo "  azd ai agent invoke study-material-workflow \"rag\" --new-session --new-conversation"
