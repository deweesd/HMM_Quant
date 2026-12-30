"""
Bayesian forecasting: closed-form models that return a forecast AND its
uncertainty, so positions can scale with confidence and a "hold" zone falls
out of the maths instead of being bolted on.

  conjugate.BayesLinearRegression   Normal-Inverse-Gamma regression
  pooled.PooledBayesRegression      per-asset coefficients shrunk toward a
                                    shared estimate (empirical Bayes)
  dlm.DynamicRegression             time-varying coefficients (Kalman / DLM)
  decision.decide                   buy / sell / hold from the predictive
  calibration                       are the stated uncertainties honest?

All closed form (no MCMC), so they are fast enough to refit inside a
walk-forward loop.
"""
