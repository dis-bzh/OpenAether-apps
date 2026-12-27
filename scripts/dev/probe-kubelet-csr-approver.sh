#!/usr/bin/env bash
# What the kubelet-csr-approver of a LIVE cluster approves and denies (apps #93): files kubelet-serving requests as made-up
# nodes (admin impersonation), one valid and the rest each wrong in one way, and reads the verdict. Needs a cluster-admin
# KUBECONFIG and the component reconciled. The keys are thrown away and the requests deleted: nothing usable is left.
#   Usage: scripts/dev/probe-kubelet-csr-approver.sh NODE_NAME_PREFIX IN_CIDR_IP OUT_OF_CIDR_IP
#   e.g.   scripts/dev/probe-kubelet-csr-approver.sh demo-dev 10.0.0.250 203.0.113.9
set -uo pipefail
P="${1:?usage: $0 NODE_NAME_PREFIX IN_CIDR_IP OUT_OF_CIDR_IP}"; IN="${2:?IN_CIDR_IP}"; OUT="${3:?OUT_OF_CIDR_IP}"
W="$(mktemp -d)"; PASS=0; FAIL=0; RUN="oa-probe-$(date +%s)"
trap 'kubectl delete csr -l openaether.io/probe='"$RUN"' --ignore-not-found >/dev/null 2>&1; rm -rf "$W"' EXIT
openssl ecparam -name prime256v1 -genkey -noout -out "$W/k" 2>/dev/null

# probe LABEL WANT(Approved|Denied) REQUESTOR CN SAN [expirationSeconds]
N=0
probe() {
  N=$((N + 1)); local name="$RUN-$N" got="" _
  openssl req -new -key "$W/k" -subj "/O=system:nodes/CN=$4" -addext "subjectAltName=$5" -out "$W/csr" 2>/dev/null
  { cat <<YAML
apiVersion: certificates.k8s.io/v1
kind: CertificateSigningRequest
metadata: {name: $name, labels: {openaether.io/probe: $RUN}}
spec:
  signerName: kubernetes.io/kubelet-serving
  usages: [digital signature, server auth]
  request: $(base64 <"$W/csr" | tr -d '\n')
YAML
    [ -z "${6:-}" ] || echo "  expirationSeconds: $6"; } | kubectl --as "$3" --as-group system:nodes --as-group system:authenticated create -f - >/dev/null 2>"$W/err" \
    || { if [ "$2" = Denied ] && grep -q 'can only create a node CSR with CN=' "$W/err"; then
           printf '  ✓ %s: refused by the API server itself (NodeRestriction)\n' "$1"; PASS=$((PASS + 1)); return; fi
         printf '  ✗ %s: not filed: %s\n' "$1" "$(head -c 200 "$W/err")"; FAIL=$((FAIL + 1)); return; }
  for _ in $(seq 20); do
    got="$(kubectl get csr "$name" -o jsonpath='{.status.conditions[0].type}')"; [ -n "$got" ] && break; sleep 0.5
  done
  if [ "$got" = "$2" ]; then printf '  ✓ %s: %s\n' "$1" "$got"; PASS=$((PASS + 1))
  else printf '  ✗ %s: %s, expected %s\n' "$1" "${got:-no verdict in 10 s}" "$2"; FAIL=$((FAIL + 1)); fi
}
A="$P-worker-900"; U="system:node:$A"
probe "a node asking for its own name and an address of the node subnet" Approved "$U" "$U" "DNS:$A,IP:$IN"
probe "another node's name"                    Denied "$U" "$U" "DNS:$P-cp-0,IP:$IN"
probe "a second name next to its own"          Denied "$U" "$U" "DNS:$A,DNS:$A.example.com,IP:$IN"
probe "its own name with a suffix"             Denied "$U" "$U" "DNS:$A.example.com,IP:$IN"
probe "an address outside the node subnet"     Denied "$U" "$U" "DNS:$A,IP:$OUT"
probe "a subject that is not the requestor"    Denied "$U" "system:node:$P-cp-0" "DNS:$P-cp-0,IP:$IN"
probe "a node whose name is not this cluster's" Denied "system:node:other-worker-0" "system:node:other-worker-0" "DNS:other-worker-0,IP:$IN"
probe "a lifetime over one year"               Denied "$U" "$U" "DNS:$A,IP:$IN" 31622400
echo "$PASS passed, $FAIL failed"
[ "$FAIL" = 0 ] && [ "$PASS" -gt 0 ]
