# OC-17 — Ciclo completo (trecho do robô)

Matriz completa dos 13 cenários e roteiro manual estão no repo do painel:
`docs/ciclo-completo-oc17.md` (app-appetito-frontend, branch
`test/ciclo-completo`). Fiscal/NFC-e fora (sprint 28/12/2026).

Cobertura neste repo, Groq e catálogo do núcleo mockados, sem rede real:

- `test/test_ciclo_completo.py` — prompt só contém o catálogo real e
  proíbe inventar item/preço; link do cardápio uma vez por resposta e só
  quando pedido; LLM fora do ar degrada com link e sem preço inventado;
  catálogo vazio não inventa item; slug inválido não gera link; conversa
  preço → link.
- `test/test_robo_chat.py` (já existia) — sem chave interna 401, sem
  `ROBO_API_KEY` 503, catálogo fora do ar responde com link
  (`catalog_unavailable`), histórico, rate limit 429, mock sinalizado.

Rodar: `pip install -r requirements.txt pytest && pytest test/`.

Não provado aqui: resposta real do Groq e WhatsApp de verdade (roteiro
manual no doc do painel); o robô busca o catálogo no núcleo pelo slug e
nunca conecta direto no Supabase.
