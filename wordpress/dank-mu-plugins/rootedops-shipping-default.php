<?php
/**
 * Show the cheapest eligible delivery rate first.
 * Pickup remains an explicit alternative.
 */
add_filter('woocommerce_package_rates', function ($rates, $package) {
    uasort($rates, function ($a, $b) {
        $pickup_methods = array('local_pickup', 'pickup_location');
        $a_pickup = in_array($a->get_method_id(), $pickup_methods, true);
        $b_pickup = in_array($b->get_method_id(), $pickup_methods, true);
        if ($a_pickup !== $b_pickup) {
            return $a_pickup ? 1 : -1;
        }
        $a_total = (float) $a->get_cost()
            + array_sum(array_map('floatval', $a->get_taxes()));
        $b_total = (float) $b->get_cost()
            + array_sum(array_map('floatval', $b->get_taxes()));
        return $a_total <=> $b_total;
    });
    return $rates;
}, 100, 2);
