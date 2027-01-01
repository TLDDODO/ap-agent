# Receipt eval (LIVE DeepSeek measurement)

source: image
mode: live

| phase | layouts | accuracy | held-out accuracy | human-queue rate | false accepts | layout failures |
| --- | --- | --- | --- | --- | --- | --- |
| layout A only | A | 0.533 | 0.533 | 0.800 | 0 | 0 |
| layout A only fields |  | receipt 1.000 / note 1.000 / qty 1.000 / signer 1.000 / date 1.000 |  |  |  |  |
| after enabling B | A,B | 0.767 | 0.750 | 0.567 | 0 | 0 |
| after enabling B fields |  | receipt 1.000 / note 1.000 / qty 1.000 / signer 1.000 / date 1.000 |  |  |  |  |
| after enabling C | A,B,C | 1.000 | 1.000 | 0.333 | 0 | 0 |
| after enabling C fields |  | receipt 1.000 / note 1.000 / qty 1.000 / signer 1.000 / date 1.000 |  |  |  |  |

## Simulated reviewer actions

- layout B: training overrides DR-B-01, DR-B-02; approval={'kind': 'simulated_reviewer_approval', 'proposal_id': 2, 'status': 'approved'}
- layout C: training overrides DR-C-01, DR-C-02; approval={'kind': 'simulated_reviewer_approval', 'proposal_id': 4, 'status': 'approved'}
