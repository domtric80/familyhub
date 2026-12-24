# Controlli di sicurezza e protocollo di qualità

## Ambito e limiti di questa modifica

Solo GitHub Actions e relativi strumenti/documentazione. Nessuna modifica alle funzionalità,
dipendenze applicative, database, produzione, collaudo o runner di Terni. Non vengono avviati
container, build applicative o script di installazione del progetto.

Il workflow `security-controls.yml` usa esclusivamente runner effimeri GitHub `ubuntu-24.04`,
con `contents: read`, senza credenziali persistenti, segreti del repository, deployment,
`pull_request_target`, permessi di scrittura o input URL di produzione. Le Actions sono bloccate
a commit; i due scanner e la configurazione Gitleaks ufficiale a versione e SHA-256. Gli otto
pacchetti di sviluppo Python sono bloccati a versione/hash, installati in ambiente temporaneo
senza eseguire installazioni dell'applicazione. I database di vulnerabilità/regole Trivy vengono
aggiornati dal fornitore: il risultato può cambiare senza variazioni del sorgente.

### Cosa viene verificato

- **Gitleaks 8.30.1:** tutta la storia disponibile nel checkout completo (`--all`), comprese
  le ref scaricate, con regole ufficiali esplicite; non è garanzia di rilevare ogni segreto né
  di raggiungere ref remote non scaricate. Nessuna richiesta di validità dei token.
- **Trivy 0.77.0:** dipendenze dei lockfile censiti in `coverage.json`, configurazioni supportate
  presenti nel checkout e Dockerfile censiti; inoltre due immagini BASE selezionate esplicitamente
  dai Dockerfile, lette dal registry remoto senza Docker daemon. La presenza dei target attesi
  nei report è verificata; non basta che lo strumento restituisca exit code zero.
- Ogni invocazione prova prima il vero scanner su una fixture volutamente insicura e priva
  di credenziali reali. Se non la riconosce, non prosegue con una falsa certificazione.
- Checksum dei file prima/dopo la scansione: nessuna modifica al checkout è ammessa.
  È un controllo di integrità durante questo job, NON monitoraggio dell'installazione in produzione.

**Non** sono analizzate immagini finali costruite dall'applicazione: le immagini base non
contengono tutti i pacchetti aggiunti nelle istruzioni successive del Dockerfile. Non si
certifica la semantica completa di Docker Compose, i servizi esterni o un'app in esecuzione.
Questi controlli affiancano SAST, Dependency Review, test applicativi e ZAP, non li sostituiscono.

### Esiti e riservatezza

- Gitleaks: qualsiasi rilevazione blocca il proprio job.
- Trivy: HIGH, CRITICAL e UNKNOWN bloccano; LOW e MEDIUM sono contati, non dichiarati risolti.
- Mancanza di lockfile npm attesi, report malformato, errore, timeout, checksum errato,
  copertura mancante o checkout modificato producono un fallimento, mai un PASS.
- Nessun `continue-on-error`, `ignore-unfixed`, esclusione CVE o configurazione ignore presa
  dal repository. Gli inline allow di Gitleaks non sono accettati. Ogni futura eccezione
  richiede motivazione verificata, responsabile e scadenza con revisione separata.
- Nei log vengono pubblicati soltanto fase fissa, conteggi e stato. Segreti, percorsi associati
  ai finding, snippet e report grezzi restano nel temporaneo del runner e non vengono caricati
  come artifact, SARIF, commenti, issue o cache. I report non sono quindi disponibili dopo il job.
- Un fallimento `INCOMPLETE` non significa vulnerabilità provata: occorre distinguere errore
  tecnico e finding. Per il dettaglio serve una riproduzione riservata autorizzata; non riattivare
  output grezzo su repository pubblici. Non pubblicare credenziali neppure se presumibilmente fittizie.
- Una PR che modifica il workflow potrebbe aggirarlo: è indispensabile la revisione indipendente
  delle modifiche a `.github/`, ai controlli e ai file di policy, oltre ai check automatici.

## Protocollo obbligatorio per nuove funzionalità/modifiche critiche

Il protocollo vale per il lavoro futuro. Non dimostra retroattivamente TDD del codice esistente.
Per ogni fase registrare PASS, FAIL, BLOCKED o N/A con motivazione verificabile. Un controllo
non eseguito o non configurato non equivale a un controllo superato. Git conserva evidenze;
GitHub Actions esegue gli strumenti; gli sviluppatori devono progettare test e requisiti.

### 1. TDD e BDD

1. Prima del codice di produzione scrivere i test del comportamento atteso e conservarne
   l'esito negativo effettivo (RED, causa prevista, comando e revisione).
2. Scrivere il minimo codice necessario al GREEN, quindi rifattorizzare rieseguendo i controlli.
3. Esprimere ogni scenario con Given–When–Then (Dato–Quando–Allora), leggibile anche al team
   funzionale. Test verdi finali, da soli, non provano che il RED sia avvenuto.

### 2. Analisi statica prima della suite applicativa

1. Lint e formattazione: correggere warning/errori, variabili inutilizzate e complessità eccessiva.
2. Type checking rigoroso per il linguaggio: niente `any` impropri o cast usati per eludere errori.
3. SAST e controlli preventivi: injection, segreti hardcodati, dipendenze vulnerabili. Analizzare
   i risultati, non limitarsi all'esecuzione dello scanner. Dopo ogni correzione ripartire qui.

I workflow applicativi preesistenti non vengono riscritti da questa PR: la sequenza globale
di tutte le loro fasi non è ancora imposta da un unico orchestratore. Il nuovo job di test CI
esegue lint e tipi prima della propria suite; gli scanner seguono i test del loro stesso gate.
Questo non certifica l'intero protocollo applicativo.

### 3. Progettazione e piramide dei test

1. Unit test di ogni funzione pura modificata, in isolamento.
2. Integration test con interazioni reali di database, file e API, esclusivamente in ambienti
   effimeri identificati, dati sintetici e nessuna credenziale/risorsa di produzione o collaudo.
3. E2E aggiornati/eseguiti per ogni flusso utente critico coinvolto.
4. Matrici parametrizzate/data-driven per combinazioni di input e output.
5. Classi di equivalenza validi/invalidi/vuoti; limiti `0`, `-1`, `min`, `max`, `max+1`,
   `null`/`None` ove pertinenti, con motivazione dei casi non applicabili.
6. Property-based testing e fuzzing per parser, algoritmi e logica critica: input malformati,
   invarianti esplicite, seed riproducibili e test di regressione per i crash scoperti.

### 4. Efficacia: copertura e mutation

1. Misurare linee e rami del codice cambiato (`if/else`, `try/catch`), leggere il report e
   coprire i nuovi rami. Non scambiare percentuale di righe per copertura di tutti i comportamenti.
2. Se configurato, eseguire mutation sui file modificati (PHP: Infection, JS/TS: Stryker,
   Python: mutmut, Java: PIT); esaminare i sopravvissuti e aggiungere asserzioni specifiche.
3. Un mutante equivalente va spiegato e verificato; non cancellare test, non usare `.skip`
   e non abbassare una soglia per ottenere verde. Non installare uno strumento nel runtime
   dell'applicazione senza una PR dedicata.

### 5. Regressione e chiusura

1. Eseguire l'intera suite applicativa e riportare comandi, revisione, ambiente, conteggi e fallimenti.
2. Per modifiche rilevanti verificare regressioni di tempi/memoria, cicli su grandi volumi,
   chiamate di rete e query N+1, con confronto riproducibile.
3. Rimuovere solo artefatti temporanei creati dal task, log di debug e codice commentato inutile.
   Mai pulire workspace o directory utente con operazioni ricorsive generiche.
4. Se una fase fallisce, correggere la causa e ripartire dalla fase 2.
5. **Tre fallimenti consecutivi dello stesso controllo: STOP e intervento umano**, con log
   sanificato e tentativi effettuati. Vietati retry infiniti, salti di test o rimozione di asserzioni.
   Il workflow non implementa retry automatici: il conteggio tra iterazioni spetta all'agente/team.

## Verifiche di questi strumenti CI (non dell'applicazione)

`test_controls.py` verifica parser, soglie, exit code, target mancanti, input limite/malformati,
250 combinazioni JSON con seed fisso, download/checksum/archivi, integrità file su repository
temporaneo, privacy, fixture positive/negative e orchestrazione con subprocess mockati.
I veri binari vengono verificati dalle fixture nei job scanner. Non sono test E2E dell'app.

L'ambiente CI Python 3.12 installa `requirements.txt` con `--require-hashes --only-binary=:all:`.
Comandi equivalenti in un ambiente di sviluppo isolato con versioni compatibili:

```text
python -m ruff format --check .github/security
python -m ruff check .github/security
python -m mypy --strict .github/security/controls.py
python -m coverage run --rcfile=.github/security/pyproject.toml -m unittest discover -s .github/security -p test_controls.py
python -m coverage report --rcfile=.github/security/pyproject.toml
```

Impostare `COVERAGE_FILE` in una cartella temporanea esterna al checkout. Le wheel nel file
requirements sono specifiche per Linux x86_64/Python 3.12: non forzare l'installazione su Windows.
Il gate impone 100% linee/rami del piccolo modulo `controls.py`, non una soglia arbitraria
applicata al software preesistente. La coverage resta metrica, non prova di correttezza.
Mutation testing non configurato da questa PR: nessun punteggio dichiarato.

Evidenza iniziale locale: RED effettivo sulle nuove verifiche di argomenti, metadati malformati
e configurazione mancante; correzioni, quindi 27 test PASS e 100% linee/rami, lint e tipi PASS.
Un problema dell'isolamento delle variabili d'ambiente nel test Windows è stato corretto senza
saltare test o cambiare il controllo d'integrità. Il primo prototipo precedeva il protocollo:
non si dichiara che tutto il modulo sia stato sviluppato retroattivamente con TDD.

## Firma, immutabilità e attivazione dei gate

La firma di commit/tag prova provenienza/autenticità, non assenza di vulnerabilità. La protezione
dei branch e dei tag impedisce riscritture accidentali secondo le regole GitHub; non è WORM contro
un amministratore che cambi le regole. Un checksum da solo non è una firma.

I tag di release esistenti non vengono spostati, cancellati o ricreati. Nessun release/deploy è
parte di questa PR. Le firme/provenienze degli artefatti distribuiti sono una fase distinta,
da integrare nel processo release con il responsabile e verificare prima del consumo.

I nuovi nomi dei check sono `Security controls policy tests`, `Gitleaks history gate`,
`Trivy dependencies and base images gate`. Diventeranno required check solo dopo il merge
del workflow nel ramo protetto e la prima esecuzione osservata, coordinando le PR esistenti.
Prima di allora questa è un'introduzione in PR, non una policy globale già operativa.

## Applicazione a FamilyHub

- Base: `master` commit `0fe0ead3c0e7f1f6551a82c77b54422b078d2b6c`.
- Copertura dichiarata: `backend/composer.lock`, `frontend/package-lock.json`,
  `backend/Dockerfile`, `frontend/Dockerfile.prod`; immagini base backend e stadio finale frontend.
- Regole esistenti sul default branch: firme richieste, divieto cancellazione/force push,
  due approvazioni e controlli di sicurezza preesistenti, preservati senza modifiche.
- Ruleset aggiunto `release-tags-immutable`: tag `v*` non aggiornabili/cancellabili, nessun bypass.
  La creazione di nuovi tag rimane consentita; il workflow release esistente prevede firma GPG.
  Il funzionamento dei segreti GPG non è attestato da questa PR.
- PR ZAP e PR di bonifica DOMPurify sono indipendenti e non vengono modificate qui.
- Suite completa app, E2E, performance e mutation dell'applicazione: **non eseguiti in questo
  intervento CI-only**, non vengono dichiarati PASS. Necessaria successiva adozione con il team.
- Coverage applicativa e mutation richiedono PR dedicate con baseline reale, strumenti di
  sviluppo (non runtime), flussi critici e budget CI. Nessuna soglia generale inventata.

## Esecuzione locale oppure GitHub?

Entrambe: cicli rapidi TDD/BDD locali, ripetizione obbligatoria in Actions prima del merge.
PHPUnit può produrre coverage con driver adeguato (Xdebug per rami; PCOV solo linee).
Mutation mirata su PR o avvio manuale; suite completa schedulata solo dopo misura dei costi.
I test devono restare gli stessi localmente e in CI. I runner Terni saranno valutati a parte
per isolamento, segreti, distruzione delle macchine di test e separazione da produzione.
