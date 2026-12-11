set +e
echo "== catalog"; curl -sS -i https://models.github.ai/catalog/models -H "Authorization: Bearer $GH_TOKEN" -H "Accept: application/vnd.github+json" | head -c 600; echo
echo "== chat"; curl -sS -i -X POST https://models.github.ai/inference/chat/completions -H "Authorization: Bearer $GH_TOKEN" -H "Accept: application/vnd.github+json" -H "X-GitHub-Api-Version: 2022-11-28" -H "Content-Type: application/json" -d '{"model":"openai/gpt-4.1-mini","messages":[{"role":"user","content":"Say hi"}]}' | head -c 900; echo
echo "== chat no auth"; curl -sS -i -X POST https://models.github.ai/inference/chat/completions -H "Content-Type: application/json" -d '{"model":"openai/gpt-4.1-mini","messages":[{"role":"user","content":"Say hi"}]}' | head -c 400; echo
echo "== env"; env | grep -iE 'proxy|runner_environment|ImageOS' 
