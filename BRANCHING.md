# Branching guide

`main` is always working and is the only branch that gets deployed. Nothing is committed to it directly: every change
is made on a feature branch and merged through a pull request.

## Branch names: `<Kind>_<Module>_<Detail>`

| Kind | Use for | Examples |
|---|---|---|
| `Connector_` | a link to an outside service | `Connector_Google_Drive`, `Connector_Zoho_Mail`, `Connector_YouTube` |
| `MCP_` | the MCP server and its tools | `MCP_Video_Tools`, `MCP_Drive_Tools`, `MCP_Mail_Tools` |
| `Feature_` | something users see | `Feature_Chat_History`, `Feature_Perplexity_Answers`, `Feature_Reports` |
| `Core_` | the engine inside | `Core_Chunking`, `Core_Diarization`, `Core_Resource_Limits` |
| `Fix_` | a bug fix | `Fix_Drive_Token_Refresh` |
| `Deploy_` | hosting and release work | `Deploy_AWS`, `Deploy_Docker` |

Use capitals for each word and underscores between them; no spaces.

## Flow
1. `git switch main && git pull`
2. `git switch -c Connector_Zoho_Mail`
3. Commit small steps with clear messages. Run the tests for the module before pushing.
4. `git push -u origin Connector_Zoho_Mail`, open a pull request into `main`, merge, then delete the branch.

## Never commit
`.env`, `.drive_key`, databases (`*.db`), videos or audio, `venv/`, `node_modules/`, model files, the vector store.
