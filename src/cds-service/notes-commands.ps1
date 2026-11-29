
# 1. Bypass self-signed TLS certificate check for this PowerShell session
add-type @"
using System.Net;
using System.Security.Cryptography.X509Certificates;
public class TrustAllCertsPolicy : ICertificatePolicy {
    public bool CheckValidationResult(
        ServicePoint srvPoint, X509Certificate certificate,
        WebRequest request, int certificateProblem) {
        return true;
    }
}
"@
[System.Net.ServicePointManager]::CertificatePolicy = New-Object TrustAllCertsPolicy
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

# 2. Re-run the OAuth2 token test (replace YOUR_ID and YOUR_SECRET)


$body = @{
    grant_type    = "password"
    client_id     = "asfgMr6t6pzVAvR4Ex2sAwyXNDyZbMKcMyHcYXNA9x4"
    client_secret = "LTM8W1WfwD2TLSLmvrzdBWzgDt8bfc9DZYjpm2zOPP-0JhMxw_W-ZmBCDiThwevsKRQ1xoFQlMWZAEKal5AWfQ"
    user_role     = "users"
    username      = "admin"
    password      = "pass"
    scope         = "openid fhirUser api:fhir"
}


Invoke-RestMethod -Uri "https://localhost:8443/oauth2/default/token" -Method Post -Body $body


curl.exe -k -s -X POST "https://127.0.0.1" `
  -H "Content-Type: application/x-www-form-urlencoded" `
  -d "grant_type=password&client_id=asfgMr6t6pzVAvR4Ex2sAwyXNDyZbMKcMyHcYXNA9x4&client_secret=LTM8W1WfwD2TLSLmvrzdBWzgDt8bfc9DZYjpm2zOPP-0JhMxw_W-ZmBCDiThwevsKRQ1xoFQlMWZAEKal5AWfQ&user_role=users&username=admin&password=pass&scope=openid+fhirUser+api:fhir+user/Patient.read+user/Condition.read+user/Observation.read+user/MedicationRequest.read"
