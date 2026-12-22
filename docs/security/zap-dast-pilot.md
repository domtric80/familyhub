# Pilota DAST passivo ZAP in GitHub Actions

## Perimetro e limiti

Il workflow `FamilyHub ZAP pilot` e indipendente da release, produzione e compose
operativi. Avvia un progetto Docker univoco `fh-zap-<run_id>-<attempt>` su un
runner GitHub-hosted Ubuntu 24.04. Non accetta URL o credenziali come input.

Questo e un **baseline anonimo HTTP**, non un penetration test, una scansione
attiva o una verifica delle pagine autenticate. Non certifica MFA, RBAC/ABAC,
TLS, WAF, S3/MinIO, antivirus o configurazione dell'hosting di produzione.
CodeQL, Semgrep, audit delle dipendenze e test applicativi restano necessari.

## Ambiente usa e getta

- Frontend reale, compilato con il Dockerfile e il lockfile del candidato.
- Backend reale, ambiente `production`, debug disattivato, senza modifica di codice.
- PostgreSQL vuoto in tmpfs: solo migration dello schema, nessun account reale,
  utente admin predefinito, seed applicativo o copia di database esistente.
- Sessione/cache su file temporanei, email in memoria e nessun worker/scheduler.
  Queste differenze dalla produzione delimitano esplicitamente la copertura.
- Ingress HTTP reale `infra/nginx/default.conf`, senza aggiungere header per
  mascherare avvisi. Solo la porta del server statico interno viene adattata a
  5173 per usare quel proxy invariato. Non si carica il compose di produzione.
- Runtime e scanner soltanto su rete Docker `internal`; nessuna porta pubblicata,
  volume/rete esterni o socket Docker montato. Solo l'installer di dipendenze,
  separato e terminato prima dello scan, ha rete per i download.
- API di controllo ZAP limitata ai loopback IPv4/IPv6 del container: non si mantiene
  l'allowlist wildcard proposta dallo script baseline per la rete applicativa.
  ZAP verifica anche Host: sono ammessi i nomi interni localhost/zap usati dal suo
  client ufficiale, ma non gli IP dei container applicativi.
- Sorgenti e configurazioni montati in sola lettura; vendor separato per il job.
  Le immagini sono fissate per digest; ZAP e la release ufficiale 2.17.1.

## Scansione e condizioni di successo

Lo script ufficiale `zap-baseline.py` esegue spider tradizionale e analisi passiva,
senza scansione attiva, Ajax spider o invio di form. Il target e fisso `http://web/`.
Gli unici percorsi ammessi sono `/`, `/login`, `/api/health`,
`/api/auth/login-context`, `/api/auth/me`, asset statici e robots/sitemap.
Si usano soltanto GET/HEAD, senza autenticazione o disattivazione della MFA.
Le tre route API sono richieste con `Accept: application/json`, come il client
JSON e il readiness probe. Una regola ZAP modifica solo quell'header di richiesta,
su quei tre URL interni e solo GET; mai risposte/header del server. Il client HTML
generico puo attivare il percorso Laravel di redirect web e non e coperto da questo
contratto API: il pilota non dichiara di aver corretto o verificato quel comportamento.

Il gate rifiuta target fuori scope, report mancanti/malformati, errori del tool,
timeout, scansioni attive, code passive non completate o copertura insufficiente.
Deve osservare in ZAP le cinque risposte attese, incluso il 401 anonimo su
`/api/auth/me`, e gli asset JS/CSS compilati con risposta 200. La prova usa la
cronologia HTTP effettiva, non i nodi intermedi sintetici del Sites Tree.
L'API `core.messages` comprende anche placeholder `TYPE_TEMPORARY=0`: solo
quelli con timestamp zero vengono scartati. La copertura richiede record reali
di proxy/spider/utente ZAP con timestamp positivo; tipi inattesi o attivi bloccano.
Una successiva risposta inattesa sulle route obbligatorie non viene mascherata
da una precedente risposta corretta: anche i risultati misti bloccano.
Nessun filtro per host viene applicato alla lettura della cronologia: richieste
effettive verso origini o percorsi non autorizzati restano bloccanti.
Il readiness probe verifica anche
che siano davvero frontend/API FamilyHub, non una pagina nginx o un redirect.

Gli alert **High** bloccano. Medium/Low/Informational restano conteggiati e
richiedono triage: non sono ignorati o cancellati. Gli exit code 0/2 del baseline
sono accettabili SOLO dopo tutte le verifiche di completezza e del report;
gli altri exit code bloccano. Nessun `continue-on-error` o `-I`.

## Riservatezza dei report

FamilyHub e pubblico: anche log e artifact di Actions non sono un archivio
riservato. Per questo il job pubblica **solo conteggi aggregati e copertura**,
senza URL, nomi/regole degli alert, token, body HTTP o evidenze di vulnerabilita.
Non scrive issue, commenti, SARIF o artifact con dettagli dello scan.

HTML/JSON completi e log ZAP esistono soltanto nella directory temporanea del
runner e non vengono conservati dopo il job. Per indagini dettagliate occorre
una riproduzione in ambiente isolato controllato o una destinazione privata
approvata separatamente. Non abilitarne l'upload pubblico per fare debug.

## Esecuzione e pulizia

Parte sulle PR pertinenti verso `master`; dopo il merge e disponibile anche da
Actions → FamilyHub ZAP pilot → Run workflow, senza parametri di destinazione.
Non ha pianificazione automatica, permessi di scrittura o segreti di produzione.
Non modifica i check obbligatori o le regole di revisione.

`cleanup.sh`, eseguito anche su fallimento, rimuove soltanto container, rete e
volume vendor di questo progetto univoco. Nessun prune o cancellazione di cartelle.
Il database tmpfs sparisce con il suo container; il runner viene poi eliminato.
Gli script rifiutano l'avvio su Docker locali o runner self-hosted.

Test della policy, senza Docker: `python -m unittest discover -s .github/dast/tests -v`.
La verifica reale di build/app/ZAP viene eseguita nel job, non simulata dai test.

## Fase successiva, fuori da questo pilota

Scansioni autenticate con utenti sintetici e flussi MFA reali, piu test per ruolo,
richiedono un progetto successivo. Active scan solo con autorizzazione esplicita
su fixture sacrificabile; mai su produzione o database condivisi.

Riferimenti: [ZAP Baseline](https://www.zaproxy.org/docs/docker/baseline-scan/),
[hook ufficiali](https://www.zaproxy.org/docs/docker/scan-hooks/).
