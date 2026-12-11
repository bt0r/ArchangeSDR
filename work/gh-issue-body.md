## Constat (test terrain par le owner, 2026-12-08)

Import SensCritique par pseudo avec le compte `btor` : le rapport affiche
« Notes importées 1, Déjà notées 15, Ignorées 310 » — soit 326 produits vus,
alors que le profil en contient bien plus. Hypothèse initiale du owner :
« il n'y a pas de pagination ».

## Investigation (vérifiée le 2026-12-08 sur l'endpoint public, sans auth)

La pagination **existe et fonctionne** (`mobile/src/features/import/senscritique.ts`,
`fetchRatedProducts` boucle offset += 100). Appel direct de la requête de
l'application :

| univers | `total` annoncé | produits réellement reçus |
|---|---|---|
| movies (offset 0/100/200) | 265 | 100 + 100 + 65 = 265 ✔ |
| tvShow | 61 | 61 en une seule page ✔ |

Total = **326 produits notés**, exactement ce que le rapport de l'app compte
(1 + 15 + 310). **L'app a bien tout reçu : la pagination n'est pas en cause.**

Le vrai goulot est l'étape de **matching** : 310 produits sur 326 sont
ignorés car « titre et année ne correspondent pas à une œuvre Popino unique ».
Seules 16 œuvres du profil de `btor` matchent le catalogue Popino.

## À investiguer / faire

1. **Root-cause du matching** : échantillonner les titres ignorés (ex. « L'Invitation »
   2026, « May » 2002, « Backrooms » 2026…) et les chercher dans le catalogue
   Popino : le matching est-il trop strict (casse, accents, année null,
   espace/ponctuation), ou le catalogue Popino ne couvre-t-il simplement pas
   ces œuvres ?
2. Vérifier s'il n'y a pas de régression du matching introduite par le
   refactor #67/#69 (comparer avec le comportement d'avant).
3. Décider du comportement cible :
   - si le matching est trop strict → corriger la normalisation (test de
     non-régression avec les titres réels du profil `btor`) ;
   - si c'est la couverture du catalogue → comportement attendu, mais le
     rapport devrait éventuellement aider l'utilisateur à comprendre.

## Critères

- Cause racine documentée dans le ticket (matching strict vs couverture).
- Correctif si le matching est en cause, avec test de non-régression utilisant
  des titres réels de la collection SensCritique publique.
- `make check` (lint + tests) vert.