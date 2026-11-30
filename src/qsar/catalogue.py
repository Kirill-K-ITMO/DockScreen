"""Dependency-free catalogue shared by the main app and isolated worker."""
MODEL_POOLS = {
    'regression': ('RandomForestRegressor','Ridge','Lasso','SVR','KNeighborsRegressor',
                   'CatBoostRegressor','XGBRegressor','ChemPropRegressor'),
    'classification': ('RandomForestClassifier','LogisticRegression','KNeighborsClassifier','AdaBoostClassifier',
                       'CatBoostClassifier','XGBClassifier','SVC','ChemPropClassifier'),
}
MODELS = tuple(name for pool in MODEL_POOLS.values() for name in pool)
FEATURE_SETS = ('ECFP','ECFP_r3','ECFP_counts','MACCS_keys','RDKit2D')


def features_for(settings,family):
    return ['Graph'] if family.startswith('ChemProp') else settings['search'].get('feature_sets',['ECFP'])


def trials_for(settings,family):
    return max(settings['search']['trials'],len(features_for(settings,family)))


def planned_trials(settings):
    return sum(trials_for(settings,family) for family in settings['search']['models'])*(settings['validation']['outer_folds']+1)
