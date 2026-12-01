# Imports procesa josla

## Mērķis

Imports ekrāna augšdaļā parādīt skaidru secību un vienu ieteicamo sākuma darbību,
saglabājot visas pašreizējās pogas un to darbību.

## Izvēlētais risinājums

Pievienot pie ekrāna virsraksta piecu soļu joslu: Savienojums, Avots, Saglabāšana,
Pārbaude/imports un Rezultāts. Soļi ir navigācijas saites uz esošajām sadaļām.
Primārā poga “Sākt importēšanu” aizved uz pirmo soli. Tā neizsauc jaunu backend
darbību un nemaina DB.

## Robežas

Šajā posmā netiek pārveidota importēšanas state machine, netiek noņemtas esošās
pogas un netiek ieviestas cilnes. Tas samazina regresijas risku un ļauj novērtēt
redzamo UX izmaiņu pirms nākamā posma.
