// Conventional-commit linting for the Hermes Agent Assistant fork.
// semantic-release's own `chore(release): plugin X` commits embed the
// generated release notes in the body and are exempt; everything else
// (including human commits) must follow Conventional Commits.
module.exports = {
  extends: ['@commitlint/config-conventional'],
  // commitlint v21+: ignores are predicates over the commit message string.
  ignores: [
    (message) => message.startsWith('chore(release)'),
    (message) => /^(merge|Merge)\b/.test(message),
  ],
};
