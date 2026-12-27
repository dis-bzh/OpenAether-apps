path "secret/data/*"     { capabilities = ["read"] }
path "secret/metadata/*" { capabilities = ["read", "list"] }
path "pki/cert/*"        { capabilities = ["read", "list"] }
path "sys/mounts"        { capabilities = ["read"] }
path "sys/policies/acl"  { capabilities = ["list"] }
path "sys/health"        { capabilities = ["read"] }
path "auth/token/lookup-self" { capabilities = ["read"] }
# Zitadel's break-glass token is an instance owner: reading it is not a read-only right (apps #186). The trailing `*` also
# covers the path with a final slash (openaether-admin.hcl says why).
path "secret/data/zitadel/iam-admin-pat*" { capabilities = ["deny"] }
