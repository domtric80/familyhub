## Scopo e rischio

Funzionalità/controlli coinvolti, issue, ramo base, revisione e ambiente isolato:

## Evidenze del protocollo di qualità

Per ogni riga: PASS / FAIL / BLOCKED / N/A motivato; comando, revisione e risultato verificabile.
Non dichiarare completato con fallimenti o controlli necessari non eseguiti.

- [ ] TDD: test prima del codice, RED previsto osservato, GREEN e Refactor documentati.
- [ ] BDD: scenari Given–When–Then leggibili e requisiti concordati.
- [ ] Lint/formattazione/complessità senza warning; tipi rigorosi senza elusioni.
- [ ] SAST, segreti, dipendenze e configurazione verificati prima della suite applicativa.
- [ ] Unit + integration reali in ambienti effimeri; E2E per flussi critici modificati.
- [ ] Parametrizzazione, classi validi/invalidi/vuoti e limiti pertinenti.
- [ ] Proprietà/invarianti e fuzz per parser/logica critica; seed e regressioni dei crash.
- [ ] Coverage linee/rami del codice nuovo; report e rami mancanti esaminati.
- [ ] Mutation se configurata: sopravvissuti analizzati e asserzioni migliorate.
- [ ] Intera regressione e sanity performance/N+1/memoria ove pertinenti.
- [ ] Pulizia dei soli temporanei del task; nessuna risorsa reale/credenziale usata.
- [ ] Nessun test saltato o asserzione rimossa per ottenere verde.
- [ ] Dopo correzioni ripetizione dalla fase 2; STOP al terzo fallimento consecutivo dello stesso controllo.

## Confini e approvazione

Non confondere integrità/firma con sicurezza. Riportare lacune residue, eccezioni motivate,
responsabile, scadenza e verifiche umane. Log sanificati: niente segreti o report sensibili pubblici.
Riferimento: `.github/security/README.md`.
