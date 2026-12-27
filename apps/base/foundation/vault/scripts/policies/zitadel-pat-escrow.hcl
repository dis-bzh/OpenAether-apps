# External Secrets copies Zitadel's break-glass token (Secret services-identity/iam-admin-pat) here, so that it outlives the
# cluster (apps #186). One path; `read` and the metadata path are what the push needs to compare and to mark its ownership.
path "secret/data/zitadel/iam-admin-pat"     { capabilities = ["create", "update", "read"] }
path "secret/metadata/zitadel/iam-admin-pat" { capabilities = ["create", "update", "read"] }
