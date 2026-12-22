# Famelack BR → M3U (SS IPTV)

Playlist **M3U** dos canais de TV ao vivo do Brasil listados no [Famelack](https://famelack.com/tv/br), otimizada para **SS IPTV** e apps IPTV compatíveis.

## Como usar no SS IPTV

1. Após publicar o repositório no GitHub, ative **GitHub Pages** (Settings → Pages → Branch `main` / root) **ou** use o raw do arquivo.
2. No SS IPTV, adicione a lista externa com uma destas URLs:

```
https://<seu-usuario>.github.io/<nome-do-repo>/playlist.m3u
```

ou (raw):

```
https://raw.githubusercontent.com/<seu-usuario>/<nome-do-repo>/main/playlist.m3u
```

3. Atualize a lista no app (SS IPTV atualiza automaticamente se configurado).

## Características

| Recurso | Detalhe |
|--------|---------|
| Fonte | Dados oficiais públicos do Famelack (`famelack-data`) — a mesma base do site |
| Atualização | A cada **6 horas** via GitHub Actions |
| Categorias | Mesmas categorias do site (Notícias, Esportes, Religioso, etc.) |
| Persistência | Canais que falham só são **removidos após 6 atualizações** consecutivas sem resposta |
| Novos canais | Incluídos automaticamente quando aparecem na fonte |
| Streams | Preferência por **HLS/m3u8 direto** (YouTube embeds são omitidos — pouco compatíveis com SS IPTV) |
| Formato | `#EXTINF` com `group-title` e `tvg-name` adequados ao SS IPTV |

## Estrutura

```
├── generate.py          # Script principal
├── playlist.m3u         # Lista gerada (usar no player)
├── channels.json        # Metadados legíveis
├── state.json           # Contadores de inatividade (persistência)
└── .github/workflows/
    └── update.yml       # Cron a cada 6h
```

## Executar localmente

```bash
python3 generate.py
```

Requisitos: Python 3.10+ (só biblioteca padrão).

O script:

1. Baixa os canais BR e o mapeamento de categorias
2. Testa cada link HLS (timeout ~12s)
3. Atualiza `state.json` (mantém histórico de falhas)
4. Gera `playlist.m3u` e `channels.json`

## Lógica de remoção de canais inativos

- **Ativo** na verificação → `inactive_count = 0`, permanece na lista  
- **Falha** → `inactive_count += 1`  
- Só sai da playlist quando `inactive_count >= 6` (≈ 36 h com cron de 6 h)  
- Canal que some do catálogo oficial também acumula falhas da mesma forma  

Assim a lista não “pisca” por instabilidades temporárias.

## Observações

- O Famelack **não hospeda** streams; os links apontam para fontes públicas (muitas vindas do projeto IPTV-org e outras fontes verificadas).
- Alguns canais podem ser geo-bloqueados ou ficar offline periodicamente.
- Este projeto não é afiliado ao Famelack; usa apenas o dataset público sob licença MIT.

## Licença

Código deste repositório: MIT.  
Dados de canais: conforme [famelack/famelack-data](https://github.com/famelack/famelack-data) (MIT).
