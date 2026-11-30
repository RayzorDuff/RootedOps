<?php
// Standalone regression of the actual Woo rate filter; no WordPress or live orders.
function add_filter($hook, $callback, $priority, $args) {
    if ($hook !== 'woocommerce_package_rates' || $priority !== 100 || $args !== 2) {
        throw new RuntimeException('Unexpected filter registration');
    }
    $GLOBALS['rate_filter'] = $callback;
}
require __DIR__ . '/../../wordpress/dank-mu-plugins/rootedops-shipping-default.php';
class FixtureRate {
    public function __construct(private string $method, private string $cost, private array $taxes = []) {}
    public function get_method_id() { return $this->method; }
    public function get_cost() { return $this->cost; }
    public function get_taxes() { return $this->taxes; }
}
function check_rates($input, $expected) {
    $output = ($GLOBALS['rate_filter'])($input, []);
    if (array_keys($output) !== $expected || count($output) !== count($input)) {
        throw new RuntimeException('Rate order or identity changed');
    }
    foreach ($output as $id => $rate) {
        if ($rate !== $input[$id]) throw new RuntimeException('Rate mutated');
    }
}
$rates = [
    'pickup:1' => new FixtureRate('local_pickup', '0'),
    'usps:1' => new FixtureRate('usps', '8', ['2']),
    'usps:2' => new FixtureRate('usps', '9', ['0']),
    'local:1' => new FixtureRate('free_shipping', '0'),
    'pickup:2' => new FixtureRate('pickup_location', '2'),
];
check_rates($rates, ['local:1', 'usps:2', 'usps:1', 'pickup:1', 'pickup:2']);
check_rates(['pickup:2'=>$rates['pickup:2'], 'pickup:1'=>$rates['pickup:1']], ['pickup:1','pickup:2']);
check_rates(['usps:1'=>$rates['usps:1']], ['usps:1']);
check_rates([], []);
check_rates(['a'=>new FixtureRate('flat_rate','2'), 'b'=>new FixtureRate('flat_rate','2')], ['a','b']);
echo "Shipping rate ordering, tax-inclusive cost, pickup alternatives, stable ties and rate identity passed.\n";
