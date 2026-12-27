path "secret/data/*"     { capabilities = ["read"] }
path "secret/metadata/*" { capabilities = ["read", "list"] }
# No ExternalSecret needs Zitadel's break-glass token, and this identity serves every platform namespace (apps #186).
path "secret/data/zitadel/iam-admin-pat*" { capabilities = ["deny"] }
