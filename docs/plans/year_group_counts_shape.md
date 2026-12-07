# Year-group counts (D09d): the data shape

For Yinka to agree, with three questions for Lydia. 7 December 2026. Not built yet.

## What the design draws

`admin/D09d Year Group Counts` and the component `admin/Nevo Admin Year Group Counts`:

- one concept at a time, chosen from a picker;
- one row per year group;
- four counts per row: knowing and understanding, application, analysis and evaluation, and reading;
- a row with fewer than five children with data on the concept is withheld: it keeps its label, and the four cells carry the words instead of numbers;
- an empty state when nothing has been worked through yet.

## What exists today, and why it isn't enough

`GET /api/v1/reports/year-groups/{yearGroup}/concepts/{conceptId}/mastery` returns one year group per call, with three level counts and `notYet`. It already applies the floor the way D09d needs it: on children with data, not on any one count, and once a row shows, every count in it shows.

It falls short of the screen in three ways:

1. It returns one year group per call, where the screen needs every row at once.
2. It has no reading count.
3. Nothing lists the concepts for the picker.

## Proposed

### The rows

`GET /api/v1/reports/concepts/{conceptId}/year-groups`

```json
{
  "conceptId": "…",
  "conceptName": "Equivalent fractions",
  "rows": [
    {
      "yearGroup": "JSS 1",
      "suppressed": false,
      "learnerCount": 21,
      "counts": {
        "knowingAndUnderstanding": 12,
        "application": 7,
        "analysisAndEvaluation": 3,
        "reading": 9
      }
    },
    {
      "yearGroup": "JSS 2",
      "suppressed": true,
      "withheldLabel": "Not reported for this year group"
    }
  ]
}
```

- **Rows:** every year group on the school's active classes, in the school's own order. The year group is the label on the class, trimmed and matched in any case, as today.
- **Suppressed rows:** carry no counts and no `learnerCount`, so nothing can be worked back out (S37). `withheldLabel` is the line drawn in the cells. Note the two wordings differ today: D09d draws "Not reported for this year group", while every other year-group report sends "Too few to report". The design is the later ruling, so this route would send the D09d line unless Lydia says otherwise.
- **Empty state:** when no child in any year group has data on the concept, `rows` is empty and the screen draws it. A school with year groups but no data at all shows the empty state, not a column of withheld rows.
- **Access:** admins and teachers of the school, as the single-year-group read allows now.

The current single-year-group route stays, so nothing built on it breaks.

### The picker

`GET /api/v1/reports/concepts`

```json
{ "concepts": [ { "conceptId": "…", "conceptName": "Equivalent fractions" } ] }
```

This lists the school's concepts that at least one child has data on, ordered by name. A concept nobody has worked on doesn't appear, so the picker never offers an empty screen.

## Questions for Lydia before it's built

1. **What a level count means.** The design says how many children "reached" each level. Today each child is counted once, at the highest level they've reached, so a child at analysis is not in the application count. The other reading counts them in every level they've reached, so the columns shrink left to right. *My recommendation: every level reached, because that's what "reached application" says.*
2. **What the reading count counts.** Reading has three states per child: reading isn't in the way, reading is likely in the way, and too little reading to say. The column could count the children for whom reading is in the way, or those for whom it isn't. *My recommendation: the children for whom reading is likely in the way, because that's the number a school can act on.* The column heading would have to say so.
3. **Children with data and no level reached.** They count toward the five but have no column. The design has no "not yet" column, so they'd be counted toward the floor and drawn nowhere. Is that right?
