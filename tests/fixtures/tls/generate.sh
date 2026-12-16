#!/bin/sh
# SYNTHETIC UNENCRYPTED TEST KEYS ONLY. Never install this CA anywhere.
set -eu
cd "$(dirname "$0")"
OPENSSL=/opt/homebrew/bin/openssl
start=20200101000000Z
end=20491231235959Z
for ca in trusted-ca untrusted-ca; do
    "$OPENSSL" genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$ca.key.pem"
    "$OPENSSL" req -new -key "$ca.key.pem" -subj "/CN=SYNTHETIC model-benchmarks $ca" -out "$ca.csr.pem"
    printf '%s\n' 'basicConstraints=critical,CA:TRUE' 'keyUsage=critical,keyCertSign,cRLSign' 'subjectKeyIdentifier=hash' > "$ca.ext"
    "$OPENSSL" x509 -req -in "$ca.csr.pem" -key "$ca.key.pem" -set_serial 1 -not_before "$start" -not_after "$end" -extfile "$ca.ext" -out "$ca.cert.pem"
done
serial=10
for leaf in good wrong-host untrusted expired; do
    ca=trusted-ca
    host=openrouter.ai
    finish=$end
    case "$leaf" in
        wrong-host) host=wrong.invalid ;;
        untrusted) ca=untrusted-ca ;;
        expired) finish=20210101000000Z ;;
    esac
    "$OPENSSL" genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$leaf.key.pem"
    "$OPENSSL" req -new -key "$leaf.key.pem" -subj "/CN=$host" -out "$leaf.csr.pem"
    printf '%s\n' 'basicConstraints=critical,CA:FALSE' 'keyUsage=critical,digitalSignature' 'extendedKeyUsage=serverAuth' 'subjectKeyIdentifier=hash' 'authorityKeyIdentifier=keyid:always' "subjectAltName=DNS:$host" > "$leaf.ext"
    "$OPENSSL" x509 -req -in "$leaf.csr.pem" -CA "$ca.cert.pem" -CAkey "$ca.key.pem" -set_serial "$serial" -not_before "$start" -not_after "$finish" -extfile "$leaf.ext" -out "$leaf.cert.pem"
    serial=$((serial + 1))
done
