# Synthetic readings simulator

Run these commands from the repository root with Python 3.13. The simulator
creates readings only for `P001`, `P002`, and `P003`. Its thresholds are project
settings for an educational prototype, not medical guidance.

## Run without AWS

The default mode prints one JSON batch per line. Each batch contains one
reading for each patient. No AWS credentials or packages are needed.

```powershell
python simulator/simulator.py --scenario normal --iterations 2 --interval 0
python simulator/simulator.py --scenario falling_oxygen --iterations 10 --interval 0
```

The second command lowers P002's SpO2 toward 89% across ten batches. It does
not change P001 or P003. The `--interval 0` setting makes this local check run
without waiting; use the default five-second interval for a live dashboard.

| Scenario | Change to P002 by the final batch |
|---|---|
| `normal` | No forced change; all three patients stay near their baselines. |
| `falling_oxygen` | SpO2 reaches 89%. |
| `high_heart_rate` | Heart rate reaches 130 bpm. |
| `fever` | Temperature reaches 39.0 °C. |

The values above are simulator targets, not clinical thresholds. Each reading
has a new `reading_id` and a UTC timestamp. See `docs/data-dictionary.md` for
fields and ranges. `--iterations` controls the number of batches;
`--interval` is the seconds between them.

## Send to your own AWS stack

The stack must already be deployed using `infra/README.md`. Install the
signing dependency once. The account owner must grant the signing IAM user or
role `execute-api:Invoke` on this stack's exact `POST /readings` method ARN,
as described in `infra/README.md` under "Ingestion route protection". A
Cognito dashboard login does not authorize simulator requests.

```powershell
python -m pip install -r simulator/requirements.txt
$stack = Read-Host 'Your own deployed stack name'
$profile = Read-Host 'AWS profile allowed to invoke POST /readings'
$outputs = aws cloudformation describe-stacks --stack-name $stack --region us-east-1 --query 'Stacks[0].Outputs' --output json | ConvertFrom-Json
$apiUrl = ($outputs | Where-Object OutputKey -eq 'ApiBaseUrl').OutputValue
if (-not $apiUrl) { throw 'ApiBaseUrl output not found for this stack' }
```

Run a normal stream, then the falling-oxygen stream:

```powershell
python simulator/simulator.py --scenario normal --iterations 3 --api-url $apiUrl --profile $profile
python simulator/simulator.py --scenario falling_oxygen --iterations 10 --api-url $apiUrl --profile $profile
```

The simulator signs each `POST /readings` request and prints accepted,
rejected, and duplicate counts for each batch. An HTTP 401 or 403 means the
signing credentials or the method-specific grant need attention. Network
failures and server errors use bounded retries and print a readable failure.
Do not paste credentials or the API URL into a tracked file.

To demonstrate a disconnected device while the others keep sending, run:

```powershell
python simulator/simulator.py --scenario normal --iterations 12 --pause-device DEV-P002-01 --pause-after 2 --api-url $apiUrl --profile $profile
```

P002 stops after two batches; P001 and P003 continue. The dashboard derives
`delayed` after 15 seconds without a P002 reading and `disconnected` after
30 seconds. The device's stored status is not changed by the simulator.
