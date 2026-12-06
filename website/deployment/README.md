# Pages deployment proposal — not active

`pages-workflow.yml.example` is an inert review draft, not a workflow in
`.github/workflows/`. It is not enabled and has not been run. It is not an
authorization to publish.

Before proposing activation, review the exact workflow and action versions,
verify the Pages publishing source and a protected `github-pages` environment,
and obtain the maintainer's separate explicit deployment authorization. Do not
assume an environment or its protection rules already exist. The proposed
workflow is manual-only and restricts deployment to the reviewed SHA on `main`.
It builds and checks the static site before producing the Pages artifact; the
deployment job requires the environment and Pages/OIDC permissions. Review
GitHub's current Pages and environment documentation before activation.

Activation and execution must be reviewed separately from the documentation
PR. If permissions or protection rules reject a deployment, stop and report the
failure; do not bypass them.
