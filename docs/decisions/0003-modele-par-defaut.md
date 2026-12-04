# ADR 0003 : Qwen2.5-0.5B (Q4_K_M) par défaut en local

**Statut :** accepté (étape a)

## Contexte
Machine de développement : 8 Go de RAM, 8 cœurs logiques, Docker Desktop (WSL2).
Le cluster kind, Prometheus, Grafana, Alertmanager, KEDA et plusieurs réplicas du LLM
devront tenir ensemble dans la mémoire allouée à WSL2.

## Décision
Qwen2.5-0.5B-Instruct en Q4_K_M (~0,5 Go) par défaut ; le 1.5B (~1,1 Go) reste dans le
registre pour des tests ponctuels. Licence Apache 2.0 pour les deux.

## Conséquences
- Qualité de réponse limitée : le jeu d'évaluation doit rester réaliste pour un 0.5B.
- Permet 2 à 3 réplicas en local, donc de tester réellement le scaling.
- Limite à mentionner dans le README : les résultats locaux ne préjugent pas d'un modèle 7B.
