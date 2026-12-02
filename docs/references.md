# Project References

This file records external resources and AI tools used for the Real-Time Patient Vital Signs Monitoring project. Contributors should update it as new sources are used so the final presentation can credit them accurately.

## AWS Documentation

| Source | How it was used | Link |
|---|---|---|
| AWS Serverless Application Model Developer Guide | Building, validating, and deploying the serverless infrastructure | https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/what-is-sam.html |
| AWS CloudFormation Template Reference | Defining and validating infrastructure resources in `infra/template.yaml` | https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/Welcome.html |
| Amazon DynamoDB Developer Guide | Designing the patients, readings, and alerts tables | https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Introduction.html |
| AWS Lambda Developer Guide | Implementing and deploying the serverless ingestion function | https://docs.aws.amazon.com/lambda/latest/dg/welcome.html |
| Amazon Cognito Developer Guide | Planning authentication, administrative user creation, and browser login | https://docs.aws.amazon.com/cognito/latest/developerguide/cognito-user-pools.html |
| Amazon S3 User Guide | Hosting the dashboard’s static frontend files | https://docs.aws.amazon.com/AmazonS3/latest/userguide/Welcome.html |
| Amazon CloudFront Developer Guide | Serving the frontend through a secure content-distribution layer | https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/Introduction.html |
| AWS IAM User Guide | Creating scoped access for project collaborators and deployed resources | https://docs.aws.amazon.com/IAM/latest/UserGuide/introduction.html |
| Amazon CloudWatch Logs User Guide | Configuring stack-managed Lambda log groups and seven-day retention | https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/WhatIsCloudWatchLogs.html |

Accessed November 28, 2026.

## Libraries and Frameworks

| Source | How it was used | Link |
|---|---|---|
| Python | Implementing the simulator, Lambda handlers, and automated tests | https://docs.python.org/3.13/ |
| Boto3 | Accessing AWS services from Python code and tests | https://boto3.amazonaws.com/v1/documentation/api/latest/index.html |
| pytest | Running the project’s Python unit and acceptance tests | https://docs.pytest.org/en/stable/ |
| Moto | Mocking AWS services, particularly DynamoDB, during unit testing | https://docs.getmoto.org/en/latest/ |
| PyYAML | Parsing the SAM/CloudFormation template in infrastructure tests | https://pyyaml.org/wiki/PyYAMLDocumentation |
| React | Building the dashboard user interface (accessed November 29, 2026) | https://react.dev/ |
| Vite | Developing and building the frontend (accessed November 29, 2026) | https://vite.dev/ |
| Vite React plugin | Enabling React support in the Vite frontend (accessed November 29, 2026) | https://github.com/vitejs/vite-plugin-react |

Accessed November 28, 2026.

## Public Datasets

No public patient dataset is currently used. The project generates synthetic readings for fictional patients and does not process real patient or protected health information. If a public dataset is introduced later, its title, publisher, URL, license, and project use must be recorded here.

## AI Tools

| Tool | How it was used | Link |
|---|---|---|
| OpenAI ChatGPT | Project brainstorming, development guidance, troubleshooting, and documentation assistance | https://chatgpt.com/ |

AI-assisted content was reviewed and validated by the project contributors.

Accessed November 28, 2026.

## Other Sources

| Source | How it was used | Availability |
|---|---|---|
| MSML 650 Cloud Computing Term Project Instructions, Fall 2026, University of Maryland | Defining the project requirements, deliverables, testing expectations, and AI-tool citation requirement | UMD Canvas, course-restricted |
| GitHub Documentation | Repository collaboration, issues, branches, pull requests, reviews, and GitHub Actions | https://docs.github.com/ |

Accessed November 28, 2026.
