# Avaliação — `jacksonjp0311-gif/cortex-artificial-cognition`

Data: 27/12/2026  
Objeto: `https://github.com/jacksonjp0311-gif/cortex-artificial-cognition` (branch `main`)  
Finalidade: decidir se há viabilidade e segurança para adotar ou integrar ao projeto Antigravity CanalQb.

## 1. Evidências coletadas

| Aspecto | Observação |
|---|---|
| Licença | MIT (`pyproject.toml`) |
| Atividade | Público, atualizado em 26/12/2026; 170 estrelas, 39 forks, 58 issues abertas |
| Tamanho / linguagens | ~40 MB; 9,17 MB de Python, 490 KB de JavaScript, 476 KB de HTML, 245 KB de TeX; scripts PowerShell, VBScript e Batch para instalação/autoinício |
| Dependências | Base: `numpy>=1.26`; extra `forge`: `torch`, `transformers`, `peft`, `datasets`, `safetensors`; Python >= 3.10 |
| Escopo declarado | Bancada local de interpretabilidade mecanicista e "harness" de IA para `Qwen4-35B-A3B`: raio-X de GGUF/Safetensors/PEFT, cirurgia de pesos em 4 bits, treino contínuo em 4 bits, visualização 3D, roteador com solucionadores exatos |
| Superfície local | Serviços próprios nas portas `8765` e `8766`, endpoints HTTP `/api/...`, invalidade de recibos via `cortex verify`, autoinício silencioso em Windows (`Launch-Cortex-Silent.vbs` + `pythonw.exe`) |
| Credenciais | Suporte a BYOK (Claude / Gemini / OpenAI) no "Harness" |
| Metodologia | `CLAIMS_AUDIT.md` (`v69.0.1`) registra auditoria independente que corrigiu alegações exageradas em Papers VII–XII; `cortex verify` checa integridade de recibos já gravados, **sem reexecutar experimentos** |

## 2. Viabilidade de integração

- **Não é um componente encaixável:** é uma aplicação de pesquisa completa com servidor, interface, CLI, pipeline de treino e instalador próprios. Não expõe uma biblioteca estável de integração para o gateway do Antigravity CanalQb.
- **Conflito de superfície:** abre portas locais próprias (8765/8766) e instala autoinício, enquanto o plugin já usa 50998/50999 e bandeja do Windows; somar serviços aumenta risco de colisão e consumo de RAM/VRAM.
- **Custo de manutenção:** 58 issues abertas, versionamento acelerado (v69–v78 em poucos meses) e código concentrado em interpretação de pesos — fora do objetivo do plugin (gestão de modelos, tokens, failover e integrações de editores).
- **Benefício marginal:** o único ponto de interesse pontual é o raio-X de arquivos GGUF/Safetensors/PEFT (`cortex xray`), útil apenas para análise forense isolada, não para o fluxo do usuário final.

## 3. Análise de segurança (alinhada às regras do projeto)

| Risco | Avaliação |
|---|---|
| Segredos e BYOK | O projeto aceita chaves de provedores de nuvem; não foi verificada política de cofre/rotação. Antes de qualquer uso, vedar credenciais do plugin e não informar chaves ao projeto. |
| Superfície HTTP local | Endpoints `/api/...` documentados sem descrição de autenticação, CSRF ou limitação de taxa; não devem ser expostos além de `127.0.0.1` sem revisão de código. |
| Execução de código | Inclui execução de Python em sandbox AST ("PoT") e carregamento de pesos/patches binários; exige revisão antes de rodar em máquina com dados reais. |
| Autoinício e persistência | Instalador cria inicialização automática via VBScript/`pythonw.exe`; acrescenta vetor de persistência não auditado. |
| Confiabilidade das métricas | Errata pública admite resultados superestimados e recibos não reexecutados; não usar afirmações do README como evidência técnica sem reprodução independente. |
| TLS e certificados | Não há evidência de validação TLS configurada para os endpoints locais; uso somente em loopback. |
| LGPD / telemetria | Sem declaração clara de coleta/retensão; não enviar dados pessoais ou de usuários ao projeto. |

## 4. Parecer

**Recomendação: NÃO adotar nem integrar ao Antigravity CanalQb neste momento.**

Motivos: escopo de pesquisa pesado e sem contrato de integração, superfície local adicional com autoinício e endpoints sem autenticação documentada, manipulação de BYOK e binários de modelos, além de histórico público de alegações corrigidas por auditoria.

Se no futuro houver interesse pontual em forense de GGUF/Safetensors, a única forma aceitável é **uso isolado e somente leitura** em máquina/ambiente separado, sem credenciais do plugin, sem autoinício, sem exposição de porta e após revisão de segurança do código executado.

## 5. Fontes

- API do repositório: `https://api.github.com/repos/jacksonjp0311-gif/cortex-artificial-cognition`
- `README.md` e `pyproject.toml` em `main`
- Errata declarada pelo próprio projeto: `CLAIMS_AUDIT.md` (`v69.0.1`), resumida no `README.md`
