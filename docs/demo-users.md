# Demo user setup and password reset

Use a demo email you control and the Cognito user pool for your stack in
`us-east-1`. The dashboard uses email and a permanent password. The stack
allows administrators to create users, and the sign-in form expects the
account to be ready before its first login.

## Find the user pool

In PowerShell, use the AWS CLI profile for your stack. Check that the selected
stack and its `CognitoUserPoolId` output match the environment you intend to
update.

```powershell
$demoStack = Read-Host 'Stack name'
$demoPool = aws cloudformation describe-stacks --region us-east-1 --stack-name $demoStack `
  --query "Stacks[0].Outputs[?OutputKey=='CognitoUserPoolId'].OutputValue | [0]" --output text
if ($LASTEXITCODE -ne 0 -or !$demoPool -or $demoPool -eq 'None') {
  throw 'The selected stack did not return a user pool ID.'
}
```

## Create the demo user

```powershell
$demoEmail = Read-Host 'Demo sign-in email'
$demoUser = aws cognito-idp admin-create-user --region us-east-1 --user-pool-id $demoPool `
  --username $demoEmail --user-attributes "Name=email,Value=$demoEmail" `
  --message-action SUPPRESS --query 'User.Username' --output text
if ($LASTEXITCODE -ne 0 -or !$demoUser -or $demoUser -eq 'None') {
  throw 'User creation failed. Check the target pool and email before retrying.'
}
```

This suppresses the invitation. Cognito initially places the account in
`FORCE_CHANGE_PASSWORD`. Keep the returned Cognito username for the next
command. The presenter signs in with the demo email.
[Cognito administrator-created accounts](https://docs.aws.amazon.com/cognito/latest/developerguide/how-to-create-user-accounts.html)

## Set or reset the permanent password

For an existing user, open the target pool's **Users** tab, locate the demo
email, and assign the user record's **Username** to `$demoUser`. Use the same
command for the first password and for a reset. Use a password manager to
generate a new password of at least twelve characters with uppercase and
lowercase letters, a digit, and a symbol. Enter it at the prompt in a private
terminal.

```powershell
$demoSecret = Read-Host 'New permanent demo password' -AsSecureString
try {
  $demoPassword = [System.Net.NetworkCredential]::new('demo', $demoSecret).Password
  aws cognito-idp admin-set-user-password --region us-east-1 --user-pool-id $demoPool `
    --username $demoUser "--password=$demoPassword" --permanent
  if ($LASTEXITCODE -ne 0) { throw 'The password change failed.' }
} finally {
  Remove-Variable demoPassword, demoSecret -ErrorAction SilentlyContinue
}
```

Use a team-approved private channel for delivery. Keep passwords, pool IDs,
client IDs, and tokens out of the repository and verification screenshots.
[Permanent password command](https://docs.aws.amazon.com/cli/latest/reference/cognito-idp/admin-set-user-password.html)

## Verify the account

1. Confirm the account is enabled and `CONFIRMED`.

   ```powershell
   aws cognito-idp admin-get-user --region us-east-1 --user-pool-id $demoPool `
     --username $demoUser --query '{Enabled:Enabled,Status:UserStatus}' --output table
   ```

2. Open the dashboard for the same user pool and client in a private browser
   window. Sign in with the demo email and new password, confirm the signed-in
   view opens, then sign out and confirm the form returns. A private window
   ensures the test uses the new password instead of a saved session.
3. If the account is `FORCE_CHANGE_PASSWORD`, use the permanent-password step
   above. If it is disabled, confirm the intended user and pool with the stack
   owner before changing account access.
